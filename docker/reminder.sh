#!/bin/bash

# ImperialReminder Bot + Dashboard Deployment Script
set -e  # Exit on any error

# Always run from the directory where this script lives (docker/)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Configuration
BOT_CONTAINER="reminder"
DASH_CONTAINER="reminder-dashboard"
BOT_IMAGE="imperial-reminder"
DASH_IMAGE="imperial-reminder-dashboard"
BACKUP_TAG_BOT="imperial-reminder:backup"
BACKUP_TAG_DASH="imperial-reminder-dashboard:backup"
HEALTH_CHECK_TIMEOUT=120  # seconds to wait for health check
LOG_TAIL_LINES=200        # lines of container logs to show when a launch fails

NO_CACHE=0
# Git branch to build from. Override at runtime with -b/--branch.
BRANCH=main
while [ $# -gt 0 ]; do
    case "$1" in
        -n|--no-cache)
            NO_CACHE=1
            ;;
        -b|--branch)
            shift
            if [ -z "$1" ]; then
                echo "Error: -b/--branch requires a branch name"
                exit 1
            fi
            BRANCH="$1"
            ;;
        --branch=*)
            BRANCH="${1#*=}"
            ;;
        -h|--help)
            echo "Usage: $0 [-n|--no-cache] [-b|--branch <name>]"
            echo "  -n, --no-cache       Build images from scratch (skip Docker layer cache)"
            echo "  -b, --branch <name>  Git branch to build from (default: Dev)"
            exit 0
            ;;
        *)
            echo "Unknown argument: $1"
            echo "Usage: $0 [-n|--no-cache] [-b|--branch <name>]"
            exit 1
            ;;
    esac
    shift
done

echo "==== Starting ImperialReminder Deployment ===="
echo "Timestamp: $(date)"
if [ "$NO_CACHE" = "1" ]; then
    echo "Mode: no-cache build"
else
    echo "Mode: cached build"
fi
echo "Branch: $BRANCH"
export GIT_REF=$BRANCH
# Source cloned inside container via Dockerfile (GIT_REF arg). No host-side git pull.

# Function to check container health
check_container_health() {
    local container=$1
    local timeout=$HEALTH_CHECK_TIMEOUT
    local elapsed=0
    local interval=5

    echo "Checking $container health..."

    while [ $elapsed -lt $timeout ]; do
        local status
        status=$(docker inspect "$container" --format='{{.State.Health.Status}}' 2>/dev/null || echo "not_found")

        if [ "$status" = "healthy" ]; then
            echo "  $container is healthy!"
            return 0
        elif [ "$status" = "unhealthy" ]; then
            echo "  $container is unhealthy!"
            return 1
        else
            echo "  Waiting for $container... (${elapsed}s/${timeout}s)"
            sleep $interval
            elapsed=$((elapsed + interval))
        fi
    done

    echo "  Health check timeout for $container"
    return 1
}

# Function to dump diagnostics for a failed launch.
# Must run BEFORE rollback - `docker compose down` destroys the containers and their logs.
dump_failure_logs() {
    local reason=$1

    echo ""
    echo "=============================================="
    echo "DEPLOYMENT FAILED: $reason"
    echo "=============================================="

    echo ""
    echo "--- Container status ---"
    docker compose ps -a 2>/dev/null || echo "  (docker compose ps unavailable)"

    for container in "$BOT_CONTAINER" "$DASH_CONTAINER"; do
        echo ""
        echo "--- $container: state ---"
        if ! docker inspect "$container" \
            --format='  status={{.State.Status}} exitcode={{.State.ExitCode}} health={{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} oomkilled={{.State.OOMKilled}}{{if .State.Error}}
  error={{.State.Error}}{{end}}' 2>/dev/null; then
            echo "  container not found (it may have failed to be created)"
            continue
        fi

        # Last healthcheck probe output - usually says exactly why /health is failing
        local probe
        probe=$(docker inspect "$container" \
            --format='{{if .State.Health}}{{range $i, $e := .State.Health.Log}}{{if $e}}exit={{$e.ExitCode}} out={{$e.Output}}
{{end}}{{end}}{{end}}' 2>/dev/null | tail -n 3)
        if [ -n "$probe" ]; then
            echo "--- $container: last healthcheck probes ---"
            echo "$probe"
        fi

        echo "--- $container: last $LOG_TAIL_LINES log lines ---"
        docker logs --tail "$LOG_TAIL_LINES" "$container" 2>&1 || echo "  (no logs available)"
    done

    echo ""
    echo "=============================================="
    echo "End of failure diagnostics"
    echo "=============================================="
}

# Function to rollback to previous version
rollback() {
    echo "Rolling back to previous version..."

    docker compose down 2>/dev/null || true

    # Restore bot backup
    if docker images "$BACKUP_TAG_BOT" --format "{{.Repository}}:{{.Tag}}" 2>/dev/null | grep -q "$BACKUP_TAG_BOT"; then
        docker rmi -f "$BOT_IMAGE" 2>/dev/null || true
        docker tag "$BACKUP_TAG_BOT" "$BOT_IMAGE"
    fi

    # Restore dashboard backup
    if docker images "$BACKUP_TAG_DASH" --format "{{.Repository}}:{{.Tag}}" 2>/dev/null | grep -q "$BACKUP_TAG_DASH"; then
        docker rmi -f "$DASH_IMAGE" 2>/dev/null || true
        docker tag "$BACKUP_TAG_DASH" "$DASH_IMAGE"
    fi

    docker compose up -d

    local rollback_ok=true
    check_container_health "$BOT_CONTAINER" || rollback_ok=false
    check_container_health "$DASH_CONTAINER" || rollback_ok=false

    if $rollback_ok; then
        echo "Rollback completed successfully"
    else
        dump_failure_logs "rollback failed - one or more containers unhealthy"
        exit 1
    fi
}

# Pre-deployment checks
echo ""
echo "--- Pre-deployment checks ---"

if ! command -v docker &> /dev/null; then
    echo "Docker is not installed or not in PATH"
    exit 1
fi

if ! command -v docker compose &> /dev/null; then
    echo "docker compose is not installed or not in PATH"
    exit 1
fi

if [ ! -f ".env" ]; then
    echo ".env file not found in $SCRIPT_DIR"
    exit 1
fi

# Backup current images if they exist
echo ""
echo "--- Backing up current images ---"

if docker images "$BOT_IMAGE" --format "{{.Repository}}:{{.Tag}}" 2>/dev/null | grep -q "$BOT_IMAGE"; then
    docker tag "$BOT_IMAGE" "$BACKUP_TAG_BOT" 2>/dev/null && echo "  Backed up $BOT_IMAGE" || echo "  Warning: Failed to backup $BOT_IMAGE"
fi

if docker images "$DASH_IMAGE" --format "{{.Repository}}:{{.Tag}}" 2>/dev/null | grep -q "$DASH_IMAGE"; then
    docker tag "$DASH_IMAGE" "$BACKUP_TAG_DASH" 2>/dev/null && echo "  Backed up $DASH_IMAGE" || echo "  Warning: Failed to backup $DASH_IMAGE"
fi

# Step 1: Build the new images while the old containers keep running.
# A failed build (network, Dockerfile, upstream) must never take the bot down.
echo ""
echo "--- Building new images ---"

BUILD_ARGS=""
if [ "$NO_CACHE" = "1" ]; then
    echo "Building (no cache)..."
    BUILD_ARGS="--no-cache"
fi

if ! docker compose build $BUILD_ARGS; then
    echo ""
    echo "==== DEPLOYMENT FAILED: image build failed ===="
    echo "The running containers were not touched."
    # One image may have built before the other failed: point both tags back
    # at the running version so a later start cannot mix old and new.
    if docker images "$BACKUP_TAG_BOT" --format "{{.Repository}}:{{.Tag}}" 2>/dev/null | grep -q "$BACKUP_TAG_BOT"; then
        docker tag "$BACKUP_TAG_BOT" "$BOT_IMAGE" 2>/dev/null || true
        docker rmi "$BACKUP_TAG_BOT" 2>/dev/null || true
    fi
    if docker images "$BACKUP_TAG_DASH" --format "{{.Repository}}:{{.Tag}}" 2>/dev/null | grep -q "$BACKUP_TAG_DASH"; then
        docker tag "$BACKUP_TAG_DASH" "$DASH_IMAGE" 2>/dev/null || true
        docker rmi "$BACKUP_TAG_DASH" 2>/dev/null || true
    fi
    exit 1
fi

# Step 2: Graceful shutdown (only once the new images exist)
echo ""
echo "--- Stopping containers ---"

if docker ps --filter "name=$BOT_CONTAINER" --filter "name=$DASH_CONTAINER" --format "{{.Names}}" | grep -qE "$BOT_CONTAINER|$DASH_CONTAINER"; then
    docker compose down --timeout 30 || {
        echo "Warning: Graceful shutdown failed, forcing stop..."
        docker kill "$BOT_CONTAINER" "$DASH_CONTAINER" 2>/dev/null || true
        docker rm -f "$BOT_CONTAINER" "$DASH_CONTAINER" 2>/dev/null || true
    }
else
    echo "  No containers were running"
fi

# Step 3: Start the images built in step 1. The previous images stay under
# their backup tags until the health checks pass (rollback restores them).
echo ""
echo "--- Starting containers ---"

if docker compose up -d --no-build; then
    echo ""
    echo "--- Waiting for health checks ---"

    all_healthy=true
    failed_containers=""
    check_container_health "$BOT_CONTAINER" || { all_healthy=false; failed_containers="$BOT_CONTAINER"; }
    check_container_health "$DASH_CONTAINER" || { all_healthy=false; failed_containers="${failed_containers:+$failed_containers, }$DASH_CONTAINER"; }

    if $all_healthy; then
        echo ""
        echo "==== Deployment Successful! ===="
        echo "Timestamp: $(date)"
        echo ""
        echo "  Bot:       $BOT_CONTAINER (port 50014)"
        echo "  Dashboard: $DASH_CONTAINER (port 54014)"

        # Clean up backup images
        docker rmi -f "$BACKUP_TAG_BOT" 2>/dev/null || true
        docker rmi -f "$BACKUP_TAG_DASH" 2>/dev/null || true

        echo ""
        echo "Following logs (Ctrl+C to exit):"
        echo "================================="
        docker compose logs -f
    else
        dump_failure_logs "health check failed for: $failed_containers"
        echo ""
        echo "Initiating rollback..."
        rollback
        exit 1
    fi
else
    dump_failure_logs "build/start failed (docker compose up returned non-zero)"
    echo ""
    echo "Initiating rollback..."
    rollback
    exit 1
fi
