/*
 * Runs Tabbycat as a cPanel "Node.js app" on CloudLinux + LiteSpeed.
 *
 * cPanel's Python apps are WSGI-only, but Tabbycat saves draw, adjudicator and
 * room changes over WebSockets. LiteSpeed does pass WebSockets to Node.js apps,
 * so this process:
 *   1. starts gunicorn (pages), daphne (WebSockets), the channels worker and a
 *      private cache server, and restarts any of them that stops;
 *   2. forwards /ws/ to daphne and everything else to gunicorn.
 *
 * Only Node's standard library is used, so there is nothing to install.
 */
'use strict'

const fs = require('fs')
const http = require('http')
const net = require('net')
const path = require('path')
const { spawn } = require('child_process')

const BASE = process.env.TABBYCAT_HOME || path.join(process.env.HOME, 'tabbycat')
const SRC = path.join(BASE, 'src')
const RUN = path.join(BASE, 'run')
const LOGS = path.join(BASE, 'logs')
const BIN = path.join(BASE, 'venv', 'bin')
const WSGI_SOCKET = path.join(RUN, 'wsgi.sock')
const ASGI_SOCKET = path.join(RUN, 'asgi.sock')
const LOCK_SOCKET = path.join(RUN, 'supervisor.sock')
const PID_FILE = path.join(RUN, 'pids.json')

const CONNECT_TIMEOUT = 40 * 1000 // Covers a cold start
const MAX_LOG_SIZE = 5 * 1024 * 1024

for (const dir of [RUN, LOGS]) {
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 })
}

// ============================================================================
// Supervisor
// ============================================================================

const COMMANDS = {
  // Cache and WebSocket messages. Reachable only through a private socket file.
  cache: [path.join(BASE, 'valkey', 'valkey-server'), [
    '--port', '0', '--unixsocket', path.join(RUN, 'cache.sock'), '--unixsocketperm', '700',
    '--maxmemory', '128mb', '--maxmemory-policy', 'allkeys-lru',
    '--save', '', '--appendonly', 'no', '--dir', RUN, '--set-proc-title', 'no',
  ]],
  web: ['gunicorn', ['wsgi:application', '--config', path.join(SRC, 'cpanel', 'gunicorn.conf.py')]],
  websockets: ['daphne', [
    '-u', ASGI_SOCKET, '--proxy-headers', '--ping-interval', '15', '--ping-timeout', '30',
    '--websocket_timeout', '10800', '--no-server-name', '--access-log', '/dev/null', 'asgi:application',
  ]],
  worker: ['python', ['manage.py', 'runworker', 'notifications', 'adjallocation', 'venues']],
}

const children = {}
let stopping = false
let lockServer = null

function log (message) {
  writeLog('supervisor', `${new Date().toISOString()} [${process.pid}] ${message}\n`)
}

function writeLog (name, data) {
  const file = path.join(LOGS, `${name}.log`)
  try {
    if (fs.existsSync(file) && fs.statSync(file).size > MAX_LOG_SIZE) {
      fs.renameSync(file, `${file}.1`)
    }
    fs.appendFileSync(file, data, { mode: 0o600 })
  } catch (e) { /* Logging must never take the site down */ }
}

// KEY=value lines; values are used literally
function readEnvFile () {
  const env = {}
  for (const line of fs.readFileSync(path.join(BASE, 'tabbycat.env'), 'utf8').split('\n')) {
    const match = line.match(/^([A-Z][A-Z0-9_]*)=(.*)$/)
    if (match) env[match[1]] = match[2]
  }
  return env
}

function savePids () {
  const pids = Object.values(children).filter(c => c.pid && c.exitCode === null).map(c => c.pid)
  fs.writeFileSync(PID_FILE, JSON.stringify(pids), { mode: 0o600 })
}

function isOurs (pid) {
  try {
    return fs.readFileSync(`/proc/${pid}/cmdline`, 'utf8').includes(BASE + path.sep)
  } catch (e) {
    return false
  }
}

function killGroup (pid, signal) {
  try { process.kill(-pid, signal) } catch (e) { /* Already gone */ }
}

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

// If an earlier supervisor was killed outright, its children are still running
async function stopLeftovers () {
  await stopLeftoverProcesses()
  for (const file of [WSGI_SOCKET, ASGI_SOCKET, `${ASGI_SOCKET}.lock`, path.join(RUN, 'cache.sock')]) {
    fs.rmSync(file, { force: true })
  }
}

async function stopLeftoverProcesses () {
  let pids = []
  try { pids = JSON.parse(fs.readFileSync(PID_FILE, 'utf8')) } catch (e) { /* First start */ }
  pids = pids.filter(isOurs)
  if (pids.length === 0) return
  log(`stopping leftover processes ${pids.join(', ')}`)
  pids.forEach(pid => killGroup(pid, 'SIGTERM'))
  for (let i = 0; i < 50 && pids.some(isOurs); i++) await sleep(200)
  pids.filter(isOurs).forEach(pid => killGroup(pid, 'SIGKILL'))
}

function start (name, delay = 1000) {
  if (stopping) return
  const [command, args] = COMMANDS[name]
  const startedAt = Date.now()
  const child = spawn(path.resolve(BIN, command), args, {
    cwd: path.join(SRC, 'tabbycat'),
    env: {
      PATH: `${BIN}:/usr/bin:/bin`,
      HOME: process.env.HOME,
      LANG: 'C.UTF-8',
      PYTHONUNBUFFERED: '1',
      TABBYCAT_RUN_DIR: RUN,
      ...readEnvFile(),
    },
    stdio: ['ignore', 'pipe', 'pipe'],
    detached: true, // Own process group, so gunicorn's workers stop with it
  })
  children[name] = child
  child.stdout.on('data', data => writeLog(name, data))
  child.stderr.on('data', data => writeLog(name, data))
  child.on('error', error => log(`${name} could not start: ${error.message}`))
  child.on('exit', (code, signal) => {
    if (stopping) return
    killGroup(child.pid, 'SIGKILL') // Workers that outlived their parent
    // Back off if it keeps failing straight away
    const next = Date.now() - startedAt > 60000 ? 1000 : Math.min(delay * 2, 30000)
    log(`${name} stopped (code ${code}, signal ${signal}); restarting in ${next} ms`)
    setTimeout(() => start(name, next), next)
  })
  savePids()
  log(`${name} started as ${child.pid}`)
}

/*
 * LiteSpeed may run several copies of this file. Whoever holds the lock socket
 * runs the children; the others only forward requests, and take over if the
 * holder goes away.
 */
function trySupervise () {
  const probe = net.connect(LOCK_SOCKET)
  probe.on('connect', () => {
    probe.on('close', () => setTimeout(trySupervise, 500 + Math.random() * 1000))
    probe.on('error', () => {})
  })
  probe.once('error', error => {
    if (error.code === 'ECONNREFUSED') {
      try { fs.unlinkSync(LOCK_SOCKET) } catch (e) { /* Someone else did */ }
    }
    if (lockServer || stopping) return
    const server = net.createServer(socket => socket.on('error', () => {}))
    server.once('error', () => setTimeout(trySupervise, 1000))
    server.listen(LOCK_SOCKET, async () => {
      lockServer = server
      log('became supervisor')
      await stopLeftovers()
      Object.keys(COMMANDS).forEach(name => start(name))
    })
  })
}

async function shutdown () {
  if (stopping) return
  stopping = true
  if (lockServer) {
    log('shutting down')
    const running = Object.values(children).filter(c => c.pid && c.exitCode === null)
    running.forEach(c => killGroup(c.pid, 'SIGTERM'))
    for (let i = 0; i < 40 && running.some(c => isOurs(c.pid)); i++) await sleep(100)
    running.filter(c => isOurs(c.pid)).forEach(c => killGroup(c.pid, 'SIGKILL'))
  }
  process.exit(0)
}

for (const signal of ['SIGTERM', 'SIGINT', 'SIGHUP', 'SIGUSR1']) {
  process.on(signal, shutdown)
}

// ============================================================================
// Proxy
// ============================================================================

// Connect to a backend, waiting while it is starting
function connectTo (socketPath, isCancelled, callback) {
  const deadline = Date.now() + CONNECT_TIMEOUT
  const attempt = () => {
    if (isCancelled()) return
    const socket = net.connect(socketPath)
    const onError = error => {
      if (['ENOENT', 'ECONNREFUSED', 'EAGAIN'].includes(error.code) && Date.now() < deadline) {
        setTimeout(attempt, 250)
      } else {
        callback(error)
      }
    }
    socket.once('error', onError)
    socket.once('connect', () => {
      socket.removeListener('error', onError)
      callback(null, socket)
    })
  }
  attempt()
}

function backendHeaders (request) {
  const headers = { ...request.headers }
  // The web server appends its own value last; anything before came from the visitor
  headers['x-forwarded-proto'] = (headers['x-forwarded-proto'] || 'http').split(',').pop().trim()
  delete headers['x-forwarded-host']
  return headers
}

function fail (response) {
  if (response.headersSent) return response.destroy()
  response.writeHead(503, { 'Content-Type': 'text/plain; charset=utf-8', 'Retry-After': '10' })
  response.end('Tabbycat is starting or temporarily unavailable. Please reload in a few seconds.\n')
}

const server = http.createServer((request, response) => {
  let closed = false
  response.on('close', () => { closed = true })
  connectTo(WSGI_SOCKET, () => closed, (error, socket) => {
    if (error) return fail(response)
    const headers = backendHeaders(request)
    headers.connection = 'close'
    const proxied = http.request({
      method: request.method, path: request.url, headers, createConnection: () => socket,
    }, reply => {
      const replyHeaders = { ...reply.headers }
      delete replyHeaders.connection
      delete replyHeaders['keep-alive']
      delete replyHeaders['transfer-encoding']
      response.writeHead(reply.statusCode, replyHeaders)
      reply.pipe(response)
      reply.on('error', () => response.destroy())
    })
    proxied.on('error', () => fail(response))
    response.on('close', () => proxied.destroy())
    request.pipe(proxied)
  })
})

server.on('upgrade', (request, client, head) => {
  client.on('error', () => client.destroy())
  // Only this site's own pages may open a WebSocket
  let originHost = null
  try { originHost = new URL(request.headers.origin).host } catch (e) { /* Missing or invalid */ }
  if (!request.url.startsWith('/ws/') || originHost !== request.headers.host) {
    return client.end('HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
  }
  connectTo(ASGI_SOCKET, () => client.destroyed, (error, backend) => {
    if (error) return client.destroy()
    const headers = Object.entries(backendHeaders(request)).map(([k, v]) => `${k}: ${v}\r\n`).join('')
    backend.write(`GET ${request.url} HTTP/1.1\r\n${headers}\r\n`)
    if (head.length) backend.write(head)
    backend.on('error', () => client.destroy())
    backend.on('close', () => client.destroy())
    client.on('close', () => backend.destroy())
    backend.pipe(client)
    client.pipe(backend)
  })
})

server.listen(process.env.PORT || 3000, '127.0.0.1')
trySupervise()
