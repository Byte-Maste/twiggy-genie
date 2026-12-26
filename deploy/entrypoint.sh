#!/bin/sh
# Entrypoint: bring the database up to date, load the dataset, then start the server.
# Both steps are safe to repeat on every start: migrations only apply new files, the seed skips existing rows.
set -e

# Genie talks to this server's own /mcp from inside the container.
export SELF_URL="${SELF_URL:-http://127.0.0.1:${PORT:-8000}}"

python -m app.migrate
python -m app.seed

exec "$@"
