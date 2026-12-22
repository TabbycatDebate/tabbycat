import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { computed, nextTick, shallowReactive, ref, toRef, watch } from 'vue'
import _ from 'lodash'
import { useCheckboxAutosave } from '../composables/useCheckboxAutosave.js'
import { useCheckboxSelection } from '../composables/useCheckboxSelection.js'
import { useSortableTable } from '../composables/useSortableTable.js'

function component (filename, props, services = {}, emit = () => {}) {
  const source = readFileSync(new URL(filename, import.meta.url), 'utf8')
  const { descriptor } = parse(source)
  assert.deepEqual(compileTemplate({ source: descriptor.template.content, filename, id: filename }).errors, [])
  const script = compileScript(descriptor, { id: filename, genDefaultAs: 'component' })
  const dependencies = {
    _, computed, nextTick, shallowReactive, ref, toRef, watch, onBeforeUnmount() {}, defineAsyncComponent: () => ({}),
    useCheckboxAutosave, useCheckboxSelection, useSortableTable, useDjangoI18n: () => ({ gettext: text => text }),
    SmartHeader: {}, SmartCell: {}, CheckCell: {}, AjaxSelectCell: {}, BallotsCell: {},
    ...services,
  }
  const setup = new Function(...Object.keys(dependencies), 'props', 'emit',
    `${script.content.replace(/^import .* from .*$/gm, '')}\nreturn component.setup(props, { expose() {}, emit })`)
  return setup(...Object.values(dependencies), props, emit)
}

const checkbox = extra => ({ component: 'check-cell', checked: false, type: 0, ...extra })

function table (cells, save = () => {}, onToggle = () => {}) {
  const events = []
  const props = shallowReactive({ tableHeaders: [{ key: 'check' }], tableContent: cells.map(cell => [cell]) })
  const view = component('./SmartTable.vue', props, {},
    (...event) => {
      events.push(event)
      if (event[0] === 'toggle-checked') onToggle(event[1])
    })
  for (const cell of cells) {
    const instance = component('./CheckCell.vue', { cellData: cell }, { useAjax: () => ({ ajaxSave: save }) },
      (...event) => events.push(event))
    view.setCellRef(cell, instance)
  }
  return { view, events, props }
}

test('bulk updates use final category state, preserve form-only changes, and save individual cells', () => {
  const cells = [checkbox({ id: 1 }), checkbox({ id: 2 }), checkbox({ noSave: true }),
    checkbox({ saveURL: '/save', id: 4 }), checkbox({ disabled: true }), checkbox({ checked: true })]
  const saves = []
  const { view, events } = table(cells, (...args) => saves.push(args))
  view.start(cells.map(cell => [cell]), 0, 0)
  view.extend(5, 0)
  view.setSelected(true)
  assert.deepEqual(cells.map(cell => cell.checked), [true, true, true, true, false, true])
  assert.equal(events.filter(([name]) => name === 'toggle-checked').length, 1)
  assert.equal(saves.length, 1)
  assert.deepEqual(saves[0][1], { id: 4, 0: true })
  assert.equal(view.selected.value.size, 0)
  view.start(cells.map(cell => [cell]), 0, 0)
  view.extend(3, 0)
  view.setSelected(false)
  assert.deepEqual(cells.map(cell => cell.checked), [false, false, false, false, false, true])
})

test('mouse drags select without toggling and suppress the release click; normal clicks still work', () => {
  const cells = [checkbox(), checkbox()]
  const { view } = table(cells)
  const listeners = new Map()
  const root = Object.freeze({ focus() {} })
  view.tableElement.value = root
  const target = row => ({ closest: selector => selector === 'td[data-row]'
    ? { dataset: { row, column: 0 }, closest: () => root } : null })
  globalThis.window = {
    addEventListener: (name, handler) => listeners.set(name, handler),
    removeEventListener: name => listeners.delete(name),
  }
  globalThis.document = { elementFromPoint: () => target(1) }
  try {
    const event = { button: 0, buttons: 1, pointerType: 'mouse', pointerId: 1, clientX: 0, clientY: 0, target: target(0) }
    view.beginSelection(event)
    listeners.get('pointerup')(event)
    let prevented = false
    const click = { detail: 1, preventDefault: () => { prevented = true }, stopPropagation() {} }
    view.preventDragClick(click)
    assert.equal(prevented, false)
    view.beginSelection(event)
    listeners.get('pointermove')({ ...event, clientY: 40, preventDefault() {} })
    listeners.get('pointerup')(event)
    view.preventDragClick(click)
    assert.equal(prevented, true)
    assert.equal(view.selected.value.size, 2)
    assert.ok(cells.every(cell => !cell.checked))
    assert.equal(listeners.size, 0)
  } finally {
    delete globalThis.window
    delete globalThis.document
  }
})

test('Space checks mixed selections, unchecks fully checked selections, and ignores repeats and other controls', () => {
  const cells = [checkbox(), checkbox({ checked: true }), checkbox({ noSave: true })]
  const { view, events } = table(cells)
  view.start(cells.map(cell => [cell]), 0, 0)
  view.extend(2, 0)
  const root = Object.freeze({})
  view.tableElement.value = root
  let prevented = 0
  const event = { target: root, repeat: false, preventDefault: () => { prevented++ } }
  view.toggleSelectedWithSpace(event)
  assert.deepEqual(cells.map(cell => cell.checked), [true, true, true])
  assert.equal(view.selected.value.size, 3)
  assert.equal(events.filter(([name]) => name === 'toggle-checked').length, 1)
  view.toggleSelectedWithSpace({ ...event, repeat: true })
  assert.deepEqual(cells.map(cell => cell.checked), [true, true, true])
  view.toggleSelectedWithSpace({ ...event, target: { matches: () => false } })
  assert.equal(prevented, 2, 'buttons and text fields keep their normal Space behavior')
  view.toggleSelectedWithSpace(event)
  assert.deepEqual(cells.map(cell => cell.checked), [false, false, false])
  view.toggleSelectedWithSpace(event)
  assert.deepEqual(cells.map(cell => cell.checked), [true, true, true], 'Space checks an entirely unchecked selection')
  assert.equal(view.selected.value.size, 3)
  view.clear()
  view.toggleSelectedWithSpace(event)
  assert.equal(prevented, 4, 'Space without a selection keeps its normal behavior')
})

test('Space on an unselected checkbox keeps native behavior', () => {
  const cells = [checkbox(), checkbox()]
  const { view } = table(cells)
  view.start(cells.map(cell => [cell]), 0, 0)
  view.extend(0, 0)
  const root = Object.freeze({})
  view.tableElement.value = root
  const target = row => ({ matches: () => true, closest: () => ({
    dataset: { row, column: 0 }, closest: () => root,
  }) })
  let prevented = 0
  const event = { target: target(1), preventDefault: () => { prevented++ } }
  view.toggleSelectedWithSpace(event)
  assert.equal(prevented, 0)
  assert.deepEqual(cells.map(cell => cell.checked), [false, false])
  view.toggleSelectedWithSpace({ ...event, target: target(0) })
  assert.equal(prevented, 1)
  assert.deepEqual(cells.map(cell => cell.checked), [true, false])
})

test('in-place row removal clears selection before another bulk action', async () => {
  const cells = [checkbox(), checkbox()]
  const { view, props, events } = table(cells)
  // Vue makes table data reactive in the real parent component.
  props.tableContent = ref(props.tableContent).value
  await nextTick()
  view.start(view.rows.value, 0, 0)
  view.extend(1, 0)
  props.tableContent.splice(0, 1)
  await nextTick()
  assert.equal(view.selected.value.size, 0)
  view.setSelected(true)
  assert.equal(events.length, 0)
})

test('cancelled drags do not steal focus, and an outside release cannot swallow keyboard clicks', () => {
  const { view } = table([checkbox(), checkbox()])
  const listeners = new Map()
  let focuses = 0
  let prevented = 0
  const root = Object.freeze({ focus: () => { focuses++ } })
  view.tableElement.value = root
  const target = { closest: () => ({ dataset: { row: 0, column: 0 }, closest: () => root }) }
  globalThis.window = {
    addEventListener: (name, handler) => listeners.set(name, handler),
    removeEventListener: name => listeners.delete(name),
  }
  globalThis.document = { elementFromPoint: () => target }
  const event = { button: 0, buttons: 1, pointerType: 'mouse', pointerId: 1, clientX: 0, clientY: 0, target }
  const click = { detail: 0, preventDefault: () => { prevented++ }, stopPropagation() {} }
  try {
    view.beginSelection(event)
    listeners.get('pointermove')({ ...event, clientY: 40, preventDefault() {} })
    listeners.get('blur')()
    assert.equal(focuses, 0)
    assert.equal(view.selected.value.size, 0)
    assert.equal(listeners.size, 0)
    view.preventDragClick(click)
    assert.equal(prevented, 0)
    view.beginSelection(event)
    listeners.get('pointermove')({ ...event, clientY: 40, preventDefault() {} })
    listeners.get('pointerup')(event)
    assert.equal(focuses, 1)
    view.preventDragClick(click)
    assert.equal(prevented, 0, 'a keyboard click after releasing outside the table is not suppressed')
  } finally {
    delete globalThis.window
    delete globalThis.document
  }
})

for (const completion of ['success', 'failure']) {
  test(`pressing Space twice queues the latest snapshot after the first save ends in ${completion}`, () => {
    const rows = ref([[checkbox({ id: 1 })], [checkbox({ id: 2 })]])
    const requests = []
    const container = component('./CheckboxTablesContainer.vue', {
      tablesData: [{ data: rows.value }], categories: [{ id: 0 }], urls: { save: '/save' },
    }, {
      TablesContainer: {}, AutoSaveCounter: {}, SvgIcon: {},
      useCookie: () => ({ getCookie: () => null }),
      useAjax: () => ({
        ajaxSave: (_url, payload, _message, success, failure) => {
          requests.push({ payload, success, failure })
        },
      }),
    })
    const { view } = table(rows.value.flat(), undefined, container.toggleChecked)
    const target = Object.freeze({})
    view.tableElement.value = target
    view.start(rows.value, 0, 0)
    view.extend(1, 0)

    const space = { target, preventDefault() {} }
    view.toggleSelectedWithSpace(space)
    view.toggleSelectedWithSpace(space)

    assert.equal(requests.length, 1)
    assert.deepEqual(Object.values(requests[0].payload).map(cell => cell.checked), [true, true])
    assert.deepEqual(rows.value.flat().map(cell => cell.checked), [false, false])

    requests[0][completion]()
    assert.equal(requests.length, 2)
    assert.deepEqual(Object.values(requests[1].payload).map(cell => cell.checked), [false, false])
  })
}

test('live team check-ins update all three availability actions, including after revocation', () => {
  const active = checkbox({ id: 1, checked: false, checked_in: false })
  const other = checkbox({ id: 2, checked: true, checked_in: false })
  const checkIn = { members: [
    { identifier: '100001', speaker: 'First', time: null },
    { identifier: '100002', speaker: 'Second', time: null },
    { identifier: '100003', speaker: 'Third', time: null },
  ] }
  const tablesData = [{
    head: [{ key: 'active' }, { key: 'active-prev' }, { key: 'checked-in' }],
    data: [[active, {}, checkIn], [other, {}, { members: [] }]],
  }]
  let receive
  const availability = component('../../availability/templates/AvailabilityTableContainer.vue', {
    tablesData, substantiveSpeakers: 3, teamsPerDebate: 2, tournamentSlug: 'example',
  }, {
    CheckboxTablesContainer: {},
    useWebSocket: options => { receive = options.handleSocketReceive },
  })

  const saves = []
  const container = component('./CheckboxTablesContainer.vue', {
    tablesData: availability.tablesData.value, categories: [{ id: 0 }], urls: { save: '/save' },
  }, {
    TablesContainer: {}, AutoSaveCounter: {}, SvgIcon: {},
    useCookie: () => ({ getCookie: () => null }),
    useAjax: () => ({
      ajaxSave: (_url, payload, _message, success) => {
        saves.push(Object.values(payload).map(cell => cell.checked))
        success()
      },
    }),
  })

  function checkInMembers (created, ...identifiers) {
    receive('checkins', { created, checkins: identifiers.map(identifier => ({ identifier, time: '10:00' })) })
  }

  checkInMembers(true, '100001', 'unrelated')
  assert.equal(availability.checkedIn.value, 0)
  assert.equal(active.checked_in, false)
  checkInMembers(true, '100002', '100003')
  assert.equal(checkIn.icon, 'check')
  checkInMembers(false, '100003')
  assert.equal(checkIn.icon, 'shuffle')
  assert.equal(availability.checkedIn.value, 1)
  assert.equal(availability.selected.value, 1)
  assert.equal(availability.deficit.value, 1)
  assert.match(checkIn.tooltip, /Third is missing/)
  assert.equal(active.checked, false)
  assert.equal(saves.length, 0)
  container.setFromCheckIns(true, false)
  assert.equal(availability.selected.value, 2)
  assert.equal(availability.rooms.value, 1)
  assert.equal(availability.deficit.value, 0)
  assert.deepEqual(saves.at(-1), [true, true])
  container.setFromCheckIns(false, true)
  assert.deepEqual(saves.at(-1), [true, false])
  checkInMembers(false, '100002')
  assert.equal(availability.checkedIn.value, 0)
  assert.equal(checkIn.icon, '')
  container.setFromCheckIns(true, true)
  assert.equal(availability.selected.value, 0)
  assert.deepEqual(saves.at(-1), [false, false])
})

test('four-team rooms count complete debates and leftover teams after manual selection', () => {
  const data = Array.from({ length: 7 }, () => [checkbox({ checked: true }), { members: [] }])
  const view = component('../../availability/templates/AvailabilityTableContainer.vue', {
    tablesData: [{ head: [{ key: 'active' }, { key: 'checked-in' }], data }],
    substantiveSpeakers: 2, teamsPerDebate: 4,
  }, { CheckboxTablesContainer: {}, useWebSocket() {} })
  assert.equal(view.rooms.value, 1)
  assert.equal(view.deficit.value, 3)
  view.tablesData.value[0].data[0][0].checked = false
  assert.equal(view.selected.value, 6)
  assert.equal(view.deficit.value, 2)
})

test('individual check-ins follow creation and revocation in a first-round table', () => {
  const active = checkbox({ id: 1, checked_in: false })
  const barcode = '100&001'
  const checkIn = { members: [{ identifier: barcode, time: null }] }
  let receive
  component('../../availability/templates/AvailabilityTableContainer.vue', {
    tablesData: [{ head: [{ key: 'active' }, { key: 'checked-in' }], data: [[active, checkIn]] }],
  }, {
    CheckboxTablesContainer: {},
    useWebSocket: options => { receive = options.handleSocketReceive },
  })

  assert.equal(checkIn.tooltip, 'Not checked in (barcode 100&amp;001)')
  receive('checkins', { created: true, checkins: [{ identifier: barcode, time: '10:00' }] })
  assert.equal(active.checked_in, true)
  assert.equal(checkIn.sort, true)
  assert.equal(checkIn.icon, 'check')
  assert.equal(checkIn.tooltip, 'checked in at 10:00')
  receive('checkins', { created: false, checkins: [{ identifier: barcode }] })
  assert.equal(active.checked_in, false)
  assert.equal(checkIn.sort, false)
  assert.equal(checkIn.icon, '')
  assert.equal(checkIn.tooltip, 'Not checked in (barcode 100&amp;001)')
})

test('Checked-In sorting follows live changes and keeps availability with each row', () => {
  const head = [{ key: 'active' }, { key: 'checked-in' }]
  const data = ['a', 'b'].map((identifier, index) => [
    checkbox({ id: identifier, checked: index === 0 }),
    { sort: false, members: [{ identifier, time: null }] },
  ])
  let receive
  const availability = component('../../availability/templates/AvailabilityTableContainer.vue', {
    tablesData: [{ head, data }],
  }, {
    CheckboxTablesContainer: {},
    useWebSocket: options => { receive = options.handleSocketReceive },
  })
  const table = component('./SmartTable.vue', {
    tableHeaders: head, tableContent: availability.tablesData.value[0].data,
  })
  const order = () => table.dataFilteredByKey.value.map(([cell]) => cell.id)
  table.updateSorting('checked-in')
  assert.deepEqual(order(), ['a', 'b'])
  receive('checkins', { created: true, checkins: [{ identifier: 'b', time: '10:00' }] })
  assert.deepEqual(order(), ['b', 'a'])
  assert.equal(table.dataFilteredByKey.value[1][0].checked, true)
  table.updateSorting('checked-in')
  assert.deepEqual(order(), ['a', 'b'])
  receive('checkins', { created: true, checkins: [{ identifier: 'a', time: '10:01' }] })
  receive('checkins', { created: false, checkins: [{ identifier: 'b' }] })
  assert.deepEqual(order(), ['b', 'a'])
})
