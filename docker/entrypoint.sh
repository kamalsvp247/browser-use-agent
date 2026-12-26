#!/bin/sh

case "$1" in
	/app/.venv/bin/python|python|python3) exec "$@" ;;
esac

exec browser-use "$@"
