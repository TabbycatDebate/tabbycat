import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { compileScript, parse } from '@vue/compiler-sfc'
import { compile, computed, createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { useDjangoI18n } from '../../templates/composables/useDjangoI18n.js'

const source = readFileSync(new URL('./ActionLogItem.vue', import.meta.url), 'utf8')
const { descriptor } = parse(source)
const script = compileScript(descriptor, { id: 'action-item', genDefaultAs: 'component' })
const component = new Function('computed', 'useDjangoI18n',
  `${script.content.replace(/^import .* from .*$/gm, '')}\nreturn component`)(computed, useDjangoI18n)
const render = compile(descriptor.template.content)

function row (data = {}) {
  const item = { user: 'Alice', type: 'Edited room', param: 'Hall', timestamp: '12:30', ...data }
  const app = createSSRApp({
    ...component,
    setup: (props, context) => ({ ...component.setup(props, context) }),
    render,
  }, { item })
  app.config.globalProperties.gettext = text => text
  app.config.globalProperties.interpolate = (text, [value]) => text.replace('%s', value)
  return renderToString(app)
}

test('ordinary entries stay compact and escape snapshot text', async () => {
  const html = await row({ param: '<b>Hall</b>' })
  assert.match(html, /Alice/)
  assert.match(html, /&lt;b&gt;Hall&lt;\/b&gt;/)
  assert.match(html, /12:30/)
  assert.doesNotMatch(html, /<details|Changed|Edit DB|API/)
})

test('API edits preview three labels and disclose the rest', async () => {
  const html = await row({ agent: 'a', fields: ['name', 'priority', 'rooms', 'description'] })
  assert.match(html, />API</)
  assert.match(html, /Changed name, priority, rooms and 1 more<\/summary>/)
  assert.match(html, />\s*description\s*</)
  const short = await row({ fields: ['name'] })
  assert.match(short, /Changed name/)
  assert.doesNotMatch(short, /<details/)
})

test('formset details start collapsed with counts and escaped names', async () => {
  const html = await row({
    agent: 'd',
    items: [
      { operation: 'updated', name: 'Hall', fields: ['priority'] },
      { operation: 'created', name: 'Lobby', fields: ['name'] },
      { operation: 'deleted', name: '<Old>', fields: [] },
      { operation: 'updated', name: 'Room', fields: ['name'] },
    ],
  })
  assert.match(html, />Edit DB</)
  assert.match(html, /<details[^>]*><summary[^>]*>\s*1 added · 2 updated · 1 deleted/)
  assert.doesNotMatch(html, /<details[^>]* open/)
  assert.match(html, /Updated<\/span> Hall.*priority/)
  assert.match(html, /Deleted<\/span> &lt;Old&gt;/)
})

test('restricted summaries never expand or show object details', async () => {
  const html = await row({ restricted: true, fields: ['name'], items: [{ operation: 'created', name: 'Private', fields: [] }] })
  assert.match(html, /Restricted/)
  assert.match(html, /Alice/)
  assert.doesNotMatch(html, /Hall|Private|Changed|<details/)
})
