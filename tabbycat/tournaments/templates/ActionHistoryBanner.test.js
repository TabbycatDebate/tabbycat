import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { compileScript, parse } from '@vue/compiler-sfc'
import { compile, createSSRApp, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'

const source = readFileSync(new URL('./ActionHistoryBanner.vue', import.meta.url), 'utf8')
const { descriptor } = parse(source)
const script = compileScript(descriptor, { id: 'history-banner', genDefaultAs: 'component' })
const render = compile(descriptor.template.content)

test('only fresh notifications offer a filtered refresh without changing the rows', async () => {
  let socket
  const component = new Function('ref', 'useDjangoI18n', 'useWebSocket',
    `${script.content.replace(/^import .* from .*$/gm, '')}\nreturn component`)(
    ref, () => ({ gettext: text => text }), options => { socket = options })
  const props = { tournamentSlug: 'demo', refreshUrl: '?agent=a&user=A%26B&page=1', actions: [{ id: 4 }] }
  const state = component.setup(props, { expose () {} })
  const html = () => renderToString(createSSRApp({ ...component, setup: () => ({ ...state }), render }, props))
  assert.deepEqual(socket.sockets, ['action_logs'])
  assert.equal(socket.getPathAdditions('/ws/', 'action_logs'), '/ws/demo/action_logs/?history=1&agent=a&user=A%26B')
  socket.handleSocketReceive('action_logs', { type: 'history_update', id: 4 })
  assert.doesNotMatch(await html(), /New actions/)
  socket.handleSocketReceive('action_logs', { type: 'history_update', id: 5 })
  socket.handleSocketReceive('action_logs', { type: 'history_update', id: 6 })
  const updated = await html()
  assert.equal(updated.match(/New actions available/g).length, 1)
  assert.match(updated, /href="\?agent=a&amp;user=A%26B&amp;page=1"/)
  assert.deepEqual(props.actions, [{ id: 4 }])
})
