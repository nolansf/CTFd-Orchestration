#!/bin/bash
#
# CTFd Infrastructure Setup Script
#
# This script sets up the complete CTFd platform with Docker challenge orchestration.
#
# Usage:
#   ./setup.sh [options]
#
# Options:
#   --domain       Domain name for production setup
#   --help         Show this help message

set -e  # Exit on error

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Script directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

# Default values
DOMAIN=""
DEPLOY_MODE=""          # samehost | remote
CLOUDFLARE_TUNNEL_TOKEN=""

# ============================================================================
# Helper Functions
# ============================================================================

print_info()    { echo -e "${BLUE}[INFO]${NC} $1"; }
print_success() { echo -e "${GREEN}[SUCCESS]${NC} $1"; }
print_warning() { echo -e "${YELLOW}[WARNING]${NC} $1"; }
print_error()   { echo -e "${RED}[ERROR]${NC} $1"; }

show_help() {
    cat << EOF
CTFd Infrastructure Setup Script

Usage: $0 [OPTIONS]

Options:
    --domain DOMAIN         Domain name
    --help                  Show this help message

EOF
}

# ====================================================================
# Cleanup Function (trap on error)
# ====================================================================
cleanup_on_error() {
    print_warning "An error occurred. Cleaning up Docker containers..."
    cd "$PROJECT_ROOT"
    docker compose down -v || true
    print_info "Cleanup complete. You can try running the script again."
}
trap cleanup_on_error ERR

# ============================================================================
# Validation Functions
# ============================================================================

check_root() {
    if [ "$EUID" -ne 0 ]; then
        print_error "This script must be run as root."
        print_info "Please run: sudo $0"
        exit 1
    fi
}

check_docker() {
    print_info "Checking Docker installation..."
    
    if ! command -v docker &> /dev/null; then
        print_error "Docker is not installed. Please install Docker first."
        print_info "Visit: https://docs.docker.com/get-docker/"
        exit 1
    fi
    
    if ! command -v docker compose &> /dev/null; then
        print_error "Docker Compose is not installed. Please install Docker Compose."
        print_info "Visit: https://docs.docker.com/compose/install/"
        exit 1
    fi
    
    # Check Docker is running
    if ! docker info &> /dev/null; then
        print_error "Docker daemon is not running. Please start Docker."
        exit 1
    fi
    
    print_success "Docker is installed and running"
}

check_internet() {
    print_info "Checking internet connectivity..."

    # Check DNS resolution
    if ! getent hosts google.com >/dev/null 2>&1; then
        print_error "DNS resolution failed."
        exit 1
    fi

    # Check outbound HTTPS connectivity
    if ! curl -s --head https://pypi.org >/dev/null; then
        print_error "No outbound internet access."
        exit 1
    fi

    print_success " Internet access OK"
}

check_ports() {
    print_info "Checking port availability..."
    
    local ports=(80 443)
    local busy=0
    for port in "${ports[@]}"; do
        if lsof -Pi :$port -sTCP:LISTEN -t >/dev/null 2>&1; then
            print_warning "Port $port is in use. Stopping existing containers..."
            busy=1
        fi
    done
    if [ $busy -eq 1 ]; then
        cd "$PROJECT_ROOT"
        docker compose down -v || true
        sleep 2
        print_info "Previous containers stopped and ports freed."
    fi
}

# ============================================================================
# Setup Functions
# ============================================================================

generate_secrets() {
    print_info "Generating secrets..."
    
    # Generate random secrets
    CTF_SECRET_KEY=$(openssl rand -hex 32 2>/dev/null || cat /dev/urandom | tr -dc 'a-zA-Z0-9' | fold -w 64 | head -n 1)
    DB_PASSWORD=$(openssl rand -hex 16 2>/dev/null || cat /dev/urandom | tr -dc 'a-zA-Z0-9' | fold -w 32 | head -n 1)
    DB_ROOT_PASSWORD=$(openssl rand -hex 16 2>/dev/null || cat /dev/urandom | tr -dc 'a-zA-Z0-9' | fold -w 32 | head -n 1)
    REDDIS_PASSWORD=$(openssl rand -hex 16 2>/dev/null || cat /dev/urandom | tr -dc 'a-zA-Z0-9' | fold -w 32 | head -n 1)
    ADMIN_PASSWORD=$(openssl rand -hex 16 2>/dev/null || cat /dev/urandom | tr -dc 'a-zA-Z0-9' | fold -w 32 | head -n 1)
    ADMIN_TOKEN=$(openssl rand -hex 32 2>/dev/null || cat /dev/urandom | tr -dc 'a-zA-Z0-9' | fold -w 64 | head -n 1)
    
    print_success "Secrets generated"
}

create_env_file() {
    print_info "Creating .env file..."
    
    local env_file="$PROJECT_ROOT/.env"

    DOCKER_GID=$(getent group docker | cut -d: -f3)
    
    if [ -f "$env_file" ]; then
        print_warning ".env file already exists"
        read -p "Overwrite? (y/N): " -n 1 -r
        echo
        if [[ ! $REPLY =~ ^[Yy]$ ]]; then
            print_info "Keeping existing .env file"
            return
        fi
        cp "$env_file" "$env_file.backup.$(date +%Y%m%d%H%M%S)"
    fi
    
    cat > "$env_file" << EOF
# CTFd Environment Configuration
# Generated on $(date)

# ============================================================================
# Security Settings
# ============================================================================

CTF_SECRET_KEY=$CTF_SECRET_KEY
DB_PASSWORD=$DB_PASSWORD
DB_ROOT_PASSWORD=$DB_ROOT_PASSWORD
REDIS_PASSWORD=$REDDIS_PASSWORD

ADMIN_NAME=admin
ADMIN_EMAIL=admin@example.com
ADMIN_PASSWORD=$ADMIN_PASSWORD
ADMIN_TOKEN=$ADMIN_TOKEN

# ============================================================================
# Domain Settings
# ============================================================================

CTF_HOST=${DOMAIN:-localhost}
LETSENCRYPT_EMAIL=admin@${DOMAIN:-example.com}
DEPLOY_MODE=${DEPLOY_MODE:-samehost}

# ============================================================================
# CTFd Configuration
# ============================================================================

REG_VISIBILITY=public
USER_MODE=teams
CHAL_VISIBILITY=public
SCORE_VISIBILITY=public
ACCT_VISIBILITY=public

# Set to true once Cloudflare tunnel is active (traffic arrives over HTTPS)
SESSION_COOKIE_SECURE=false

# ============================================================================
# Email Settings (Optional)
# ============================================================================

MAIL_FROM=noreply@${DOMAIN:-example.com}
MAIL_SERVER=
MAIL_PORT=587
MAIL_USER=
MAIL_PASS=
MAIL_TLS=true
MAIL_SSL=false

# ============================================================================
# WebShell Plugin Settings
# ============================================================================

WEBSHELL_IMAGE=ctf-webshell:latest
WEBSHELL_ISOLATED_NETWORK=webshell_isolated_net
CHALLENGE_NETWORK=challenge_net
WEBSHELL_MAX_IDLE_MINUTES=60

# ============================================================================
# Advanced Settings
# ============================================================================

CHALLENGE_NETWORK_SUBNET=172.30.0.0/16
CLEANUP_INTERVAL=30
DEFAULT_TIMEOUT=120
MAX_CONTAINERS_PER_CHALLENGE=50

DOCKER_GID=$DOCKER_GID
EOF
    
    chmod 600 "$env_file"
    print_success ".env file created at $env_file"
}

setup_nginx() {
    print_info "Setting up nginx for environment..."
    
    # Create nginx directory structure
    mkdir -p "$PROJECT_ROOT/nginx/conf.d"

    # Modify nginx config (no SSL)
    local nginx_conf="$PROJECT_ROOT/nginx/conf.d/default.conf"
    
    # Create development nginx config
   cat > "$nginx_conf" << 'EOF'
# HTTP-only nginx config — run scripts/tls.sh to upgrade to HTTPS
 
# Correctly maps the Upgrade header for WebSocket connections.
# Without this, non-WebSocket connections get "Connection: upgrade"
# which breaks keep-alive and some HTTP clients.
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}
 
upstream ctfd {
    server ctfd:8000;
    keepalive 32;
}
 
server {
    listen 80;
    server_name DOMAIN_PLACEHOLDER;
 
    # Upload size for CTFd file attachments
    client_max_body_size 20M;
 
    # ACME challenge for Let's Encrypt (used by tls.sh)
    location /.well-known/acme-challenge/ {
        root /var/www/certbot;
    }
 
    location / {
        proxy_pass http://ctfd;
        proxy_redirect off;
 
        # Disable buffering — required for WebSocket and Server-Sent Events.
        # With buffering on, nginx holds response data until a buffer fills,
        # which stalls the terminal output stream entirely.
        proxy_buffering off;
        proxy_request_buffering off;
 
        proxy_set_header Host              $host;
        proxy_set_header X-Real-IP         $remote_addr;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
 
        # HTTP/1.1 + correct Connection header are required for WebSocket.
        # $connection_upgrade resolves to "upgrade" for WS, "close" otherwise.
        proxy_http_version 1.1;
        proxy_set_header Upgrade    $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
 
        # Timeouts.
        # proxy_read_timeout is the critical one for WebSocket — it defines
        # how long nginx waits for data on the proxied connection before
        # closing it.  The default 60s/300s kills idle shells.
        # 3600s = 1 hour; the webshell idle cleanup evicts containers
        # independently via the plugin's webshell_idle_timeout setting.
        proxy_connect_timeout  60s;
        proxy_send_timeout   3600s;
        proxy_read_timeout   3600s;
        send_timeout         3600s;
    }
}
EOF
    
    print_success "Nginx configuration created at $nginx_conf"
}

build_images() {
    print_info "Building challenge images..."

    # Build the competitor webshell image
    # This image is used for every team's interactive shell container.
    local webshell_dir="$PROJECT_ROOT/CTFd/plugins/webshell/webshell_docker"
    if [ -d "$webshell_dir" ]; then
        print_info "Building ctf-webshell:latest from $webshell_dir ..."
        docker build --no-cache -t ctf-webshell:latest "$webshell_dir"
        print_success "ctf-webshell:latest built successfully" || print_warning "Failed to build ctf-webshell:latest — competitors will not get shells"
    else
        print_warning "webshell-image/ directory not found at $webshell_dir"
        print_info "Create it with: mkdir -p $webshell_dir"
        print_info "Then place Dockerfile and entrypoint.sh inside it"
    fi
    
    # # Build pwn template
    # if [ -d "$PROJECT_ROOT/challenges/pwn-template" ]; then
    #     print_info "Building pwn-template challenge..."
    #     cd "$PROJECT_ROOT/challenges/pwn-template/deploy"
    #     docker build -t heap_playground:latest . || print_warning "Failed to build pwn-template"
    #     cd "$PROJECT_ROOT"
    # fi
    # 
    # # Build web template
    # if [ -d "$PROJECT_ROOT/challenges/web-template" ]; then
    #     print_info "Building web-template challenge..."
    #     cd "$PROJECT_ROOT/challenges/web-template/deploy"
    #     docker build -t template_engine:latest . || print_warning "Failed to build web-template"
    #     cd "$PROJECT_ROOT"
    # fi
    # 
    # # Build webshell image
    # if [ -d "$PROJECT_ROOT/CTFd/plugins/webshell/webshell_docker" ]; then
    #     print_info "Building webshell image..."
    #     cd "$PROJECT_ROOT/CTFd/plugins/webshell/webshell_docker"
    #     docker build -t ctf-webshell:latest . || print_warning "Failed to build webshell"
    #     cd "$PROJECT_ROOT"
    # fi
    
    print_success "Challenge images built"
}

start_services() {
    print_info "Starting CTFd services..."
    cd "$PROJECT_ROOT"
    docker compose build --no-cache
    docker compose up -d
    print_success "Services started"
}

setup_ctfd() {
    # Source .env so credentials are available
    local env_file="$PROJECT_ROOT/.env"
    if [ -f "$env_file" ]; then
        set -a; source "$env_file"; set +a
    fi

    local admin_name="${ADMIN_NAME:-admin}"
    local admin_email="${ADMIN_EMAIL:-admin@example.com}"
    local admin_password="${ADMIN_PASSWORD:-admin}"
    local user_mode="${USER_MODE:-teams}"
    local ctf_name="${CTF_NAME:-CTF}"

    # ── Step 1: Wait for nginx to accept connections first ───────────────────
    print_info "Waiting for nginx to accept connections..."
    local nginx_waited=0
    local nginx_max=60
    until curl -s --max-time 2 -o /dev/null http://localhost/ 2>/dev/null; do
        sleep 2
        nginx_waited=$((nginx_waited + 2))
        echo -n "."
        if [ $nginx_waited -ge $nginx_max ]; then
            print_error "nginx did not respond after ${nginx_max}s — check: docker logs ctfd-nginx"
            return 1
        fi
    done
    echo ""
    print_success "nginx is up (waited ${nginx_waited}s)"

    # ── Step 2: Wait for the /setup page specifically ─────────────────────────
    # nginx comes up before CTFd finishes DB migrations. We poll /setup directly
    # until it returns a page containing the nonce field.
    print_info "Waiting for CTFd setup page (DB migrations may take a moment)..."
    local nonce=""
    local waited=0
    local max_wait=120

    while [ $waited -lt $max_wait ]; do
        local page
        page=$(curl -s --max-time 5 -c /tmp/ctfd_setup_cookies.txt http://localhost/setup 2>/dev/null)

        # Check if setup page is present (contains the nonce field)
        # CTFd renders: <input id="nonce" name="nonce" type="hidden" value="<token>">
        # so name= comes BEFORE value= — match the value at the end of the tag
        if echo "$page" | grep -q 'name="nonce"'; then
            nonce=$(echo "$page" \
                | grep -o 'name="nonce"[^>]*value="[^"]*"\|value="[^"]*"[^>]*name="nonce"' \
                | grep -o 'value="[^"]*"' \
                | cut -d'"' -f2)
            if [ -n "$nonce" ]; then
                print_success "Setup page ready (waited ${waited}s)"
                break
            fi
        fi

        # Empty page + no nonce = CTFd not ready yet, or already configured.
        # Check HTTP code from what we already fetched to detect redirect.
        if [ -z "$page" ]; then
            local http_code
            http_code=$(curl -s --max-time 5 -o /dev/null -w "%{http_code}" http://localhost/setup 2>/dev/null)
            if [ "$http_code" = "302" ]; then
                print_info "CTFd already configured — skipping setup"
                rm -f /tmp/ctfd_setup_cookies.txt
                return 0
            fi
        fi

        sleep 3
        waited=$((waited + 3))
        echo -n "."
    done
    echo ""

    if [ -z "$nonce" ]; then
        print_error "CTFd setup page did not become available after ${max_wait}s"
        print_info "Check logs with: docker logs ctfd"
        rm -f /tmp/ctfd_setup_cookies.txt
        return 1
    fi

    # ── Step 3: Submit setup form ─────────────────────────────────────────────
    print_info "Submitting setup form (admin: $admin_name)..."

    local http_code
    http_code=$(curl -s \
        -b /tmp/ctfd_setup_cookies.txt \
        -c /tmp/ctfd_setup_cookies.txt \
        -o /tmp/ctfd_setup_response.txt \
        -w "%{http_code}" \
        -X POST http://localhost/setup \
        -H "Content-Type: application/x-www-form-urlencoded" \
        --data-urlencode "ctf_name=${ctf_name}" \
        --data-urlencode "ctf_description=" \
        --data-urlencode "user_mode=${user_mode}" \
        --data-urlencode "name=${admin_name}" \
        --data-urlencode "email=${admin_email}" \
        --data-urlencode "password=${admin_password}" \
        --data-urlencode "nonce=${nonce}")

    rm -f /tmp/ctfd_setup_cookies.txt /tmp/ctfd_setup_response.txt

    if [ "$http_code" = "302" ] || [ "$http_code" = "200" ]; then
        echo ""
        echo "==============================================="
        echo "  Setup Complete!"
        echo "==============================================="
        echo ""
        print_success "CTFd configured successfully!"
        print_success "  URL:      http://${CTF_HOST:-localhost}"
        print_success "  Login:    $admin_name"
        print_success "  Password: $admin_password"
    else
        print_error "Setup POST returned HTTP $http_code — check: docker logs ctfd"
    fi
}

https() {
    cd "$PROJECT_ROOT/scripts"
    chmod +x ./https.sh
    ./https.sh
}

show_next_steps() {
    
    echo ""
    echo "Useful commands:"
    echo "  Check status:       docker compose ps"
    echo "  View CTFd logs:     docker compose logs -f ctfd"
    echo "  View Traefik logs:  docker compose logs -f traefik"
    echo "  View tunnel logs:   docker compose logs -f cloudflared"
    echo "  Stop services:      docker compose down"
    echo "  Restart CTFd:       docker compose restart ctfd"
    echo ""

    if [ -n "$DOMAIN" ]; then
        echo "To enable HTTPS with Let's Encrypt:"
        echo "  1. Obtain certificate:"
        echo "     docker compose run --rm certbot certonly --webroot -w /var/www/certbot -d $DOMAIN"
        echo ""
        echo "  2. Update nginx config to enable HTTPS"
        echo "     (Create nginx/conf.d/https.conf with SSL configuration)"
        echo ""
        echo "  3. Restart nginx:"
        echo "     docker compose restart nginx"
        echo ""
    fi
}

# ============================================================================
# Main Script
# ============================================================================

main() {
    # Parse arguments
    while [[ $# -gt 0 ]]; do
        case $1 in
            --domain)
                [ -z "$2" ] && { print_error "--domain requires a value"; exit 1; }
                DOMAIN="$2"
                shift 2
                ;;
            --help)
                show_help
                exit 0
                ;;
            *)
                print_error "Unknown option: $1"
                show_help
                exit 1
                ;;
        esac
    done
    
    echo "==============================================="
    echo "  CTFd Infrastructure Setup"
    echo "==============================================="
    echo
    
    # Run checks
    check_root
    check_docker
    check_internet
    check_ports
    
    # Generate secrets
    generate_secrets
    
    # Create environment file
    create_env_file
    
    # Setup nginx configurations
    setup_nginx
    
    # Build challenge images
    build_images
    
    # Start services
    start_services

    # Headless CTFd setup
    setup_ctfd

    # Show next steps
    show_next_steps
}

# Run main function
main "$@"