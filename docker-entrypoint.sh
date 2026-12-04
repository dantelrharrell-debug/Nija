#!/bin/bash
# Docker entrypoint script for NIJA API
# Handles database initialization and migrations before starting the app

set -e

echo "🚀 NIJA Platform - Starting API Server"
echo "========================================"

# Wait for PostgreSQL to be ready
attempts=0
echo "⏳ Waiting for PostgreSQL..."
until python -c "from database.db_connection import init_database, test_connection; init_database(); exit(0 if test_connection() else 1)" 2>/dev/null; do
    attempts=$((attempts + 1))
    if [ "$attempts" -ge 15 ]; then
        echo "PostgreSQL readiness could not be verified; API not started." >&2
        exit 1
    fi
    echo "   PostgreSQL is unavailable - sleeping"
    sleep 2
done

echo "✅ PostgreSQL is ready"

# Use one guarded PostgreSQL transaction. Do not start on migration failure.
echo "🔄 Preparing database schema..."
python -I scripts/prepare_mobile_schema.py
echo "✅ Database schema is ready"

echo "========================================"
echo "✨ Starting FastAPI application..."
echo ""

# Execute the main command (passed as arguments)
exec "$@"
