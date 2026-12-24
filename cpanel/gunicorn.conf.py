import os

bind = 'unix:' + os.path.join(os.environ['TABBYCAT_RUN_DIR'], 'wsgi.sock')
umask = 0o077
workers = int(os.environ.get('WEB_CONCURRENCY', '4'))
worker_class = 'gthread'
threads = int(os.environ.get('WEB_THREADS', '4'))
timeout = 120
preload_app = True  # Load the app before workers are forked; saves RAM
max_requests = 2000  # Bound memory growth
max_requests_jitter = 200
worker_tmp_dir = os.environ['TABBYCAT_RUN_DIR']
control_socket_disable = True
