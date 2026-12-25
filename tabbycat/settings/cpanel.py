"""Settings for running on shared cPanel hosting (CloudLinux + LiteSpeed).

Selected with ON_CPANEL=1. Values come from an environment file kept outside
the repository; see cpanel/README.md.
"""

import os

import dj_database_url
from django.db.backends.postgresql.features import DatabaseFeatures

# ==============================================================================
# PostgreSQL 13
# ==============================================================================

# Django 5.2 officially supports PostgreSQL 14+, and refuses to connect to older
# servers. The hosting provides 13. Tabbycat's test suite passes on it, so only
# the version check is relaxed. Remove this once the server is upgraded.
DatabaseFeatures.minimum_database_version = (13,)

DATABASES = {
    'default': dj_database_url.parse(
        os.environ['DATABASE_URL'],
        conn_max_age=60,
        conn_health_checks=True,
    ),
}

# ==============================================================================
# Security
# ==============================================================================

DEBUG = False
SECRET_KEY = os.environ['DJANGO_SECRET_KEY']  # No fallback: core.py's default is public
ALLOWED_HOSTS = os.environ['ALLOWED_HOSTS'].split(',')

# cpanel/server.js sets this header from the web server's own value
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# ==============================================================================
# Redis
# ==============================================================================

REDIS_URL = os.environ['REDIS_URL']

CACHES = {
    'default': {
        'BACKEND': 'django_redis.cache.RedisCache',
        'LOCATION': REDIS_URL,
        'OPTIONS': {
            'CLIENT_CLASS': 'django_redis.client.DefaultClient',
            'SOCKET_CONNECT_TIMEOUT': 5,
            'SOCKET_TIMEOUT': 60,
            'IGNORE_EXCEPTIONS': True,
        },
    },
}

CHANNEL_LAYERS = {
    'default': {
        'BACKEND': 'channels_redis.core.RedisChannelLayer',
        'CONFIG': {'hosts': [REDIS_URL]},
    },
}

# Keep people logged in if Redis restarts during a tournament
SESSION_ENGINE = 'django.contrib.sessions.backends.cached_db'

# ==============================================================================
# Email (optional; off until EMAIL_HOST is set)
# ==============================================================================

if os.environ.get('EMAIL_HOST'):
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    EMAIL_HOST = os.environ['EMAIL_HOST']
    EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '465'))
    EMAIL_HOST_USER = os.environ['EMAIL_HOST_USER']
    EMAIL_HOST_PASSWORD = os.environ['EMAIL_HOST_PASSWORD']
    EMAIL_USE_SSL = EMAIL_PORT == 465
    EMAIL_USE_TLS = EMAIL_PORT == 587
    EMAIL_TIMEOUT = 20
    DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', EMAIL_HOST_USER)
    SERVER_EMAIL = DEFAULT_FROM_EMAIL
