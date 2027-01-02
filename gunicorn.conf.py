# gunicorn reads this file automatically - "gunicorn royalfam_backend.wsgi" stays the same.
# Default gunicorn serves ONE request at a time; this serves many in parallel.
import os

workers = int(os.environ.get("WEB_CONCURRENCY", 2))
worker_class = "gthread"
threads = 4
keepalive = 5
timeout = 60