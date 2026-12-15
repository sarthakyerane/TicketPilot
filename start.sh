#!/bin/bash
# Compatibility entrypoint; the Python supervisor handles child shutdown.
exec python run.py
