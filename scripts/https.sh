#!/bin/bash
#
# tls.sh — Obtain a Let's Encrypt certificate and upgrade nginx to HTTPS
#
# Run this AFTER setup.sh has completed and DNS for your domain
# is pointing at this machine's public IP.
#
# Usage (from project root):
#   sudo ./scripts/tls.sh
#
# What this script does:
#   1. Validates the domain is set and DNS resolves here
#   2. Requests a certificate from Let's Encrypt via certbot webroot
#   3. Rewrites nginx/conf.d/default.conf with full HTTPS configuration
#   4. Reloads nginx (zero downtime)
#   5. Sets SESSION_COOKIE_SECURE=true in .env and restarts CTFd
#   6. Installs a cron job for automatic certificate renewal
#
# Idempotent: safe to re-run if the certificate request failed previously.

set -e

# ── Colours ──────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; NC='\033[0m'
print_info()    { echo -e "${BLUE}[INFO]${NC} $1"; }
print_success() { echo -e "${GREEN}[SUCCESS]${NC} $1"; }
print_warning() { echo -e "${YELLOW}[WARNING]${NC} $1"; }
print_error()   { echo -e "${RED}[ERROR]${NC} $1"; }

# ── Paths ─────────────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
ENV_FILE="$PROJECT_ROOT/.env"
NGINX_CONF="$PROJECT_ROOT/nginx/conf.d/default.conf"

# ── Load .env ─────────────────────────────────────────────────────────────────
if [ ! -f "$ENV_FILE" ]; then
    print_error ".env file not found at $ENV_FILE"
    print_info "Run setup.sh first."
    exit 1
fi
set -a; source "$ENV_FILE"; set +a

DOMAIN="${CTF_HOST:-}"
EMAIL="${LETSENCRYPT_EMAIL:-admin@${DOMAIN}}"

# ── Pre-flight checks ─────────────────────────────────────────────────────────

check_root() {
    if [ "$EUID" -ne 0 ]; then
        print_error "This script must be run as root."
        print_info "Please run: sudo $0"
        exit 1
    fi
}

check_domain() {
    if [ -z "$DOMAIN" ] || [ "$DOMAIN" = "localhost" ]; then
        print_error "CTF_HOST is not set to a real domain in .env"
        print_info "Set CTF_HOST=yourdomain.com in $ENV_FILE and re-run."
        exit 1
    fi
    print_info "Domain: $DOMAIN"
    print_info "Email:  $EMAIL"
}

check_dns() {
    print_info "Checking DNS resolution for $DOMAIN..."

    # Get the domain's public IP
    local resolved_ip
    resolved_ip=$(dig +short "$DOMAIN" A 2>/dev/null | tail -1)

    if [ -z "$resolved_ip" ]; then
        print_error "DNS lookup for $DOMAIN returned nothing."
        print_info "Make sure an A record for $DOMAIN points to this server."
        exit 1
    fi

    # Get this machine's public IP
    local my_ip
    my_ip=$(curl -s --max-time 5 https://api.ipify.org 2>/dev/null || \
            curl -s --max-time 5 https://ifconfig.me 2>/dev/null || \
            hostname -I | awk '{print $1}')

    print_info "Domain resolves to: $resolved_ip"
    print_info "This machine's IP:  $my_ip"

    if [ "$resolved_ip" != "$my_ip" ]; then
        print_warning "DNS mismatch — $DOMAIN resolves to $resolved_ip but this machine is $my_ip"
        print_warning "Let's Encrypt will fail if the domain does not point here."
        read -p "Continue anyway? (y/N): " -n 1 -r; echo
        [[ ! $REPLY =~ ^[Yy]$ ]] && exit 1
    else
        print_success "DNS check passed — $DOMAIN → $resolved_ip"
    fi
}

check_port_80() {
    print_info "Checking nginx is serving port 80..."
    local http_code
    http_code=$(curl -s --max-time 5 -o /dev/null -w "%{http_code}" "http://$DOMAIN/" 2>/dev/null || echo "000")
    if [ "$http_code" = "000" ]; then
        print_error "Port 80 is not reachable at http://$DOMAIN/"
        print_info "Make sure nginx is running: docker compose ps"
        exit 1
    fi
    print_success "Port 80 reachable (HTTP $http_code)"
}

check_docker() {
    if ! docker compose -f "$PROJECT_ROOT/docker-compose.yml" ps --quiet nginx 2>/dev/null | grep -q .; then
        print_error "nginx container is not running."
        print_info "Start it first: cd $PROJECT_ROOT && docker compose up -d"
        exit 1
    fi
}

# ── Certificate acquisition ───────────────────────────────────────────────────
install_mkcert() {
    print_info "Installing mkcert for local test certificate..."

    if ! command -v mkcert &>/dev/null; then
        apt-get install -y --no-install-recommends libnss3-tools curl >/dev/null 2>&1 || true
        local arch
        arch=$(uname -m)
        local mkcert_bin="mkcert-v1.4.4-linux-amd64"
        [ "$arch" = "aarch64" ] && mkcert_bin="mkcert-v1.4.4-linux-arm64"
        curl -sLo /usr/local/bin/mkcert \
            "https://github.com/FiloSottile/mkcert/releases/download/v1.4.4/${mkcert_bin}"
        chmod +x /usr/local/bin/mkcert
        print_success "mkcert installed"
    else
        print_info "mkcert already installed"
    fi

    # Install the local CA into system + browser trust stores
    mkcert -install
    print_success "Local CA installed — browser will trust the certificate"
}

request_test_certificate() {
    print_info "Generating local test certificate with mkcert..."

    local cert_dir="$PROJECT_ROOT/nginx/certs"
    mkdir -p "$cert_dir"

    mkcert \
        -cert-file "$cert_dir/fullchain.pem" \
        -key-file  "$cert_dir/privkey.pem" \
        localhost 127.0.0.1 ::1

    print_success "Test certificate generated at $cert_dir"
}

request_certificate() {
    if [ "$TEST_MODE" = true ]; then
        install_mkcert
        request_test_certificate
        return
    fi

    local staging_flag=""
    if [ "$STAGING" = true ]; then
        staging_flag="--staging"
        print_info "Requesting STAGING certificate from Let's Encrypt for $DOMAIN..."
    else
        print_info "Requesting certificate from Let's Encrypt for $DOMAIN..."
    fi
    print_info "Requesting certificate from Let's Encrypt for $DOMAIN..."

    # Check if a valid cert already exists
    if docker compose -f "$PROJECT_ROOT/docker-compose.yml" run --rm certbot \
            certificates 2>/dev/null | grep -q "$DOMAIN"; then
        print_info "Certificate already exists — will attempt renewal if needed."
        docker compose -f "$PROJECT_ROOT/docker-compose.yml" run --rm certbot \
            renew --webroot -w /var/www/certbot --quiet
        print_success "Certificate renewed (or already up to date)"
        return
    fi

    # Request a new certificate
    docker compose -f "$PROJECT_ROOT/docker-compose.yml" run --rm certbot \
        certonly \
        $staging_flag \
        --webroot \
        --webroot-path /var/www/certbot \
        --email "$EMAIL" \
        --agree-tos \
        --no-eff-email \
        --domain "$DOMAIN" \
        --non-interactive

    print_success "Certificate obtained for $DOMAIN"
}

# ── nginx HTTPS config ────────────────────────────────────────────────────────

write_nginx_https_config() {
    print_info "Writing HTTPS nginx configuration..."

    # Back up the current config
    cp "$NGINX_CONF" "${NGINX_CONF}.http-backup.$(date +%Y%m%d%H%M%S)"

    # Cert paths differ between test mode (mkcert) and production (Let's Encrypt)
    local cert_path key_path
    if [ "$TEST_MODE" = true ]; then
        cert_path="/etc/nginx/certs/fullchain.pem"
        key_path="/etc/nginx/certs/privkey.pem"
    else
        cert_path="/etc/letsencrypt/live/${DOMAIN}/fullchain.pem"
        key_path="/etc/letsencrypt/live/${DOMAIN}/privkey.pem"
    fi

    # Write using printf to avoid any shell variable expansion issues
    printf '%s\n' \
        '# HTTPS nginx config — generated by https.sh' \
        '# HTTP backup saved alongside this file.' \
        '' \
        'map $http_upgrade $connection_upgrade {' \
        '    default upgrade;' \
        "    ''      close;" \
        '}' \
        '' \
        'upstream ctfd {' \
        '    server ctfd:8000;' \
        '    keepalive 32;' \
        '}' \
        '' \
        '# HTTP → HTTPS redirect' \
        'server {' \
        '    listen 80;' \
        "    server_name ${DOMAIN};" \
        '' \
        '    location /.well-known/acme-challenge/ {' \
        '        root /var/www/certbot;' \
        '    }' \
        '' \
        '    location / {' \
        '        return 301 https://$host$request_uri;' \
        '    }' \
        '}' \
        '' \
        '# HTTPS' \
        'server {' \
        '    listen 443 ssl;' \
        '    http2  on;' \
        "    server_name ${DOMAIN};" \
        '' \
        "    ssl_certificate     ${cert_path};" \
        "    ssl_certificate_key ${key_path};" \
        '' \
        '    ssl_protocols       TLSv1.2 TLSv1.3;' \
        '    ssl_ciphers         ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:DHE-RSA-AES128-GCM-SHA256;' \
        '    ssl_prefer_server_ciphers off;' \
        '    ssl_session_cache   shared:SSL:10m;' \
        '    ssl_session_timeout 1d;' \
        '    ssl_session_tickets off;' \
        '    ssl_stapling        on;' \
        '    ssl_stapling_verify on;' \
        '    resolver            8.8.8.8 8.8.4.4 valid=300s;' \
        '    resolver_timeout    5s;' \
        '' \
        '    add_header Strict-Transport-Security "max-age=63072000; includeSubDomains; preload" always;' \
        '    add_header X-Frame-Options           DENY                                           always;' \
        '    add_header X-Content-Type-Options    nosniff                                        always;' \
        '    add_header Referrer-Policy           "strict-origin-when-cross-origin"              always;' \
        '' \
        '    client_max_body_size 20M;' \
        '' \
        '    location /.well-known/acme-challenge/ {' \
        '        root /var/www/certbot;' \
        '    }' \
        '' \
        '    location / {' \
        '        proxy_pass         http://ctfd;' \
        '        proxy_redirect     off;' \
        '        proxy_buffering         off;' \
        '        proxy_request_buffering off;' \
        '' \
        '        proxy_set_header   Host              $host;' \
        '        proxy_set_header   X-Real-IP         $remote_addr;' \
        '        proxy_set_header   X-Forwarded-For   $proxy_add_x_forwarded_for;' \
        '        proxy_set_header   X-Forwarded-Proto $scheme;' \
        '' \
        '        proxy_http_version 1.1;' \
        '        proxy_set_header   Upgrade           $http_upgrade;' \
        '        proxy_set_header   Connection        $connection_upgrade;' \
        '' \
        '        proxy_connect_timeout  60s;' \
        '        proxy_send_timeout   3600s;' \
        '        proxy_read_timeout   3600s;' \
        '        send_timeout         3600s;' \
        '    }' \
        '}' \
        > "$NGINX_CONF"

    print_success "nginx config updated at $NGINX_CONF"
}

reload_nginx() {
    print_info "Reloading nginx..."

    if ! docker compose -f "$PROJECT_ROOT/docker-compose.yml" \
            exec nginx nginx -t 2>/dev/null; then
        print_error "nginx config test failed — restoring HTTP backup"
        local backup
        backup=$(ls -t "${NGINX_CONF}.http-backup."* 2>/dev/null | head -1)
        if [ -n "$backup" ]; then
            cp "$backup" "$NGINX_CONF"
            print_info "Restored: $backup"
        fi
        exit 1
    fi

    docker compose -f "$PROJECT_ROOT/docker-compose.yml" exec nginx nginx -s reload

    print_success "nginx reloaded with HTTPS config"
}

update_session_cookie_secure() {
    print_info "Setting SESSION_COOKIE_SECURE=true in .env..."
    if grep -q "^SESSION_COOKIE_SECURE=" "$ENV_FILE"; then
        sed -i 's/^SESSION_COOKIE_SECURE=.*/SESSION_COOKIE_SECURE=true/' "$ENV_FILE"
    else
        echo "SESSION_COOKIE_SECURE=true" >> "$ENV_FILE"
    fi

    print_info "Restarting CTFd to apply secure cookie flag..."
    docker compose -f "$PROJECT_ROOT/docker-compose.yml" restart ctfd

    # Wait for CTFd to come back
    local waited=0
    until curl -s --max-time 3 -o /dev/null "https://$DOMAIN/" 2>/dev/null; do
        sleep 3; waited=$((waited+3))
        echo -n "."
        [ $waited -ge 60 ] && { echo; print_warning "CTFd taking longer than expected — check: docker logs ctfd"; break; }
    done
    echo
    print_success "CTFd restarted with secure cookies"
}

install_renewal_cron() {
    print_info "Installing auto-renewal cron job..."
    local cron_job="0 3 * * * cd $PROJECT_ROOT && docker compose run --rm certbot renew --quiet && docker compose exec nginx nginx -s reload >> /var/log/certbot-renew.log 2>&1"
    if ! crontab -l 2>/dev/null | grep -qF "certbot renew"; then
        (crontab -l 2>/dev/null; echo "# CTFd certbot auto-renewal"; echo "$cron_job") | crontab -
        print_success "Renewal cron installed (runs daily at 03:00)"
    else
        print_info "Renewal cron already installed"
    fi
}

verify_https() {
    print_info "Verifying HTTPS is working..."
    local http_code
    http_code=$(curl -s --max-time 10 -o /dev/null -w "%{http_code}" "https://$DOMAIN/" 2>/dev/null || echo "000")

    if [ "$http_code" = "200" ] || [ "$http_code" = "302" ]; then
        print_success "HTTPS is working — https://$DOMAIN/ returned HTTP $http_code"
    else
        print_warning "HTTPS check returned HTTP $http_code — may still be propagating"
        print_info "Test manually: curl -I https://$DOMAIN/"
    fi

    # Check HTTP redirects to HTTPS
    local redirect_code
    redirect_code=$(curl -s --max-time 5 -o /dev/null -w "%{http_code}" "http://$DOMAIN/" 2>/dev/null || echo "000")
    if [ "$redirect_code" = "301" ]; then
        print_success "HTTP → HTTPS redirect is working"
    else
        print_warning "HTTP redirect returned $redirect_code (expected 301) — may need a moment"
    fi
}

show_summary() {
    echo ""
    echo "================================================"
    echo "  HTTPS Setup Complete"
    echo "================================================"
    echo ""
    if [ "$TEST_MODE" = true ]; then
        print_success "  URL:         https://localhost"
        print_success "  Certificate: mkcert (locally trusted)"
        print_warning "  This certificate only works on this machine."
        print_warning "  Run with --domain for a production certificate."
    else
        print_success "  URL:         https://${DOMAIN}"
        print_success "  Certificate: /etc/letsencrypt/live/${DOMAIN}/"
        print_success "  Auto-renew:  daily cron at 03:00"
    fi
    echo ""
    echo "Useful commands:"
    echo "  nginx test:    docker compose exec nginx nginx -t"
    echo "  nginx reload:  docker compose exec nginx nginx -s reload"
    if [ "$TEST_MODE" = false ]; then
        echo "  Check cert:    docker compose run --rm certbot certificates"
        echo "  Force renew:   docker compose run --rm certbot renew --force-renewal"
        echo "  Renew log:     tail -f /var/log/certbot-renew.log"
    fi
    echo ""
}

# ── Main ──────────────────────────────────────────────────────────────────────

main() {
    echo "================================================"
    if [ "$TEST_MODE" = true ]; then
        echo "  CTFd HTTPS Setup (Local Test Mode)"
    elif [ "$STAGING" = true ]; then
        echo "  CTFd HTTPS Setup (Let's Encrypt Staging)"
    else
        echo "  CTFd HTTPS Setup"
    fi
    echo "================================================"
    echo ""

    check_root
    check_domain
    check_docker

    if [ "$TEST_MODE" = true ]; then
        # Skip DNS and port 80 checks — localhost doesn't need them
        print_info "Skipping DNS and port checks (test mode)"

        # Mount the certs directory into nginx if not already in compose
        local cert_dir="$PROJECT_ROOT/nginx/certs"
        mkdir -p "$cert_dir"

        request_certificate     # runs install_mkcert + request_test_certificate
        write_nginx_https_config
        reload_nginx
        update_session_cookie
        # Skip renewal cron — mkcert certs don't expire for years
        verify_https
    else
        check_dns
        check_port_80
        request_certificate
        write_nginx_https_config
        reload_nginx
        update_session_cookie_secure
        install_renewal_cron
        verify_https
    fi

    show_summary
}

main "$@"