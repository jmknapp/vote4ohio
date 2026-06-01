"""Gunicorn config for production (vote4ohio.com)."""
import os

bind = os.environ.get("GUNICORN_BIND", "127.0.0.1:5322")
workers = int(os.environ.get("GUNICORN_WORKERS", "2"))
timeout = 120
worker_tmp_dir = "/dev/shm"
chdir = os.path.dirname(os.path.abspath(__file__))
