# Docker file lists all the commands needed to setup a fresh linux instance to
# run the application specified. docker-compose does not use this.

# Grab a python image
FROM python:3.15
SHELL ["/bin/bash", "--login", "-c"]

# Just needed for all things python (note this is setting an env variable)
ENV PYTHONUNBUFFERED 1
# Needed for correct settings input
ENV IN_DOCKER 1

# Setup Node/NPM
RUN apt-get update
RUN apt-get install -y curl nginx
RUN curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.39.7/install.sh | bash

# Copy all our files into the baseimage and cd to that directory
WORKDIR /tcd
COPY . /tcd/

ARG TABBYCAT_USE_REDIS_CHANNELS_CACHE=
ENV TABBYCAT_USE_REDIS_CHANNELS_CACHE=${TABBYCAT_USE_REDIS_CHANNELS_CACHE}

RUN nvm install && nvm use

# Set git to use HTTPS (SSH is often blocked by firewalls)
RUN git config --global url."https://".insteadOf git://

# Install our node/python requirements
RUN pip install --upgrade pip
RUN pip install pipenv
RUN pipenv install --system --deploy \
    && ./bin/pipenv-install-redis-channels-cache.sh --deploy
RUN npm ci

# Compile all the static files
RUN npm run build
RUN python ./tabbycat/manage.py collectstatic --noinput -v 0

# Nginx workers must be able to traverse and read the collected root assets.
RUN chmod a+rx /tcd /tcd/tabbycat /tcd/tabbycat/staticfiles /tcd/tabbycat/staticfiles/root \
    && chmod a+r /tcd/tabbycat/staticfiles/root/robots.txt \
                 /tcd/tabbycat/staticfiles/root/favicon.ico \
                 /tcd/tabbycat/staticfiles/root/navigatorPush.service.js
