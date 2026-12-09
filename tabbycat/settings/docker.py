# ==============================================================================
# Docker
# ==============================================================================

import os

from .postgres_channels_cache import postgres_channel_layers, postgres_database_cache

ALLOWED_HOSTS = ['*']

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'tabbycat',
        'USER': 'tabbycat',
        'PASSWORD': 'tabbycat',
        'HOST': 'db',
        'PORT': 5432,  # Non-standard to prevent collisions,
    },
}

if os.environ.get('TABBYCAT_USE_REDIS_CHANNELS_CACHE', '').lower() in ('1', 'true', 'yes'):
    redis_url = os.environ.get('REDIS_URL', 'redis://redis:6379')
    CACHES = {
        'default': {
            'BACKEND': 'django_redis.cache.RedisCache',
            'LOCATION': redis_url,
            'OPTIONS': {
                'CLIENT_CLASS': 'django_redis.client.DefaultClient',
                'SOCKET_CONNECT_TIMEOUT': 5,
                'SOCKET_TIMEOUT': 60,
            },
        },
    }
    CHANNEL_LAYERS = {
        'default': {
            'BACKEND': 'channels_redis.core.RedisChannelLayer',
            'CONFIG': {
                'hosts': [{'address': redis_url, 'socket_timeout': 10}],
                'group_expiry': 10800,
            },
        },
    }
else:
    CACHES = postgres_database_cache()
    CHANNEL_LAYERS = postgres_channel_layers(DATABASES['default'])
