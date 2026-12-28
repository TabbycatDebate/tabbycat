import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { computed, ref, toRef } from 'vue'
import _ from 'lodash'
import { normaliseSearch, searchGroups } from './checkinSearch.js'

const source = readFileSync(new URL('./CheckInStatusContainer.vue', import.meta.url), 'utf8')
const { descriptor } = parse(source)
const script = compileScript(descriptor, { id: 'checkins-test', genDefaultAs: 'component' })
const gettext = text => text
const tct = (text, values) => {
  let index = 0
  return text.replace(/%s/g, () => values[index++])
}

// Run the actual component setup with only its browser services stubbed.
const setup = new Function('props', '_', 'computed', 'ref', 'toRef', 'useWebSocket', 'useDjangoI18n', 'normaliseSearch', 'searchGroups', 'SearchInput', 'SvgIcon',
  `${script.content.replace(/^import .* from .*$/gm, '')}\nreturn component.setup(props, { expose() {} })`)
const person = (id, type, extra = {}) => ({
  id, type, name: `${type} ${id}`, identifier: [`id-${id}`],
  institution: { code: 'UNI', name: 'University' }, ...extra,
})
const speaker = (id, team = 'Team A', extra = {}) => person(id, 'Speaker', { team, ...extra })
const event = id => ({ identifier: `id-${id}`, time: '2026-10-03T08:00:00Z' })
const create = (props = {}) => setup({ teamSize: 2, forAdmin: true, teamCodes: false, showAdjudicatorInstitutions: true, ...props },
  _, computed, ref, toRef, () => ({ sendToSocket() {} }), () => ({ gettext, interpolate: tct, tct }), normaliseSearch, searchGroups, {}, {})

test('component template compiles', () => {
  const template = compileTemplate({ source: descriptor.template.content, filename: 'CheckInStatusContainer.vue', id: 'checkins-test' })
  assert.deepEqual(template.errors, [])
})

test('tooltips identify speakers and adjudicators after switching to By Person', () => {
  const view = create({ speakers: [speaker(1)], adjudicators: [person(2, 'Adjudicator')] })
  view.setListContext('speakerGroupings', 'Speaker', true)
  const tooltips = view.peopleByType.value.map(view.getToolTipForEntity)
  assert.match(tooltips[0], /an adjudicator from University/)
  assert.match(tooltips[1], /a speaker from University/)
  assert.match(view.getToolTipForEntity(person(3, 'Adjudicator', { institution: null, identifier: [null] })), /an adjudicator of no institutional affiliation with no identifier/)
  view.showCodeNames.value = true
  assert.equal(view.getToolTipForEntity(person(2, 'Adjudicator')), 'Adjudicator 2, an adjudicator')
})

test('present counts and filters include viable partial teams for two and three speakers', () => {
  for (const teamSize of [2, 3]) {
    const speakers = Array.from({ length: teamSize }, (_, index) => speaker(index + 1))
    const initialEvents = Array.from({ length: teamSize - 1 }, (_, index) => event(index + 1))
    const view = create({ teamSize, speakers, initialEvents })
    assert.equal(view.stats.value.Present, 1)
    assert.equal(view.stats.value.Absent, 0)
    view.setListContext('filterByPresence', 'Present', true)
    assert.equal(view.entitiesByPresence.value.length, 1)
    assert.match(view.getEntityStatusClass(view.annotatedTeams.value[0]), /viable-checkins-team/)
    view.events.value = []
    assert.equal(view.stats.value.Present, 0)
    assert.equal(view.entitiesByPresence.value.length, 0)
    view.setListContext('filterByPresence', 'Absent', true)
    assert.equal(view.entitiesByPresence.value.length, 1)
  }
  const view = create({ teamSize: 3, speakers: [speaker(1), speaker(2), speaker(3)], initialEvents: [event(1)] })
  assert.equal(view.stats.value.Present, 0)
  view.events.value.push(event(2), event(3))
  assert.equal(view.stats.value.Present, 1)
  assert.match(view.getEntityStatusClass(view.annotatedTeams.value[0]), /bg-success/)
})

test('teams with fewer speakers than usual are green once all of them are checked in', () => {
  const statusClass = (props) => {
    const view = create(props)
    return view.getEntityStatusClass(view.annotatedTeams.value[0]).trim()
  }
  const alone = [speaker(1)]
  const pair = [speaker(1), speaker(2)]
  for (const teamSize of [2, 3]) {
    assert.equal(statusClass({ teamSize, speakers: alone, initialEvents: [event(1)] }), 'text-uppercase text-bg-success')
    assert.equal(statusClass({ teamSize, speakers: alone }), 'text-uppercase text-bg-secondary')
  }
  assert.equal(statusClass({ teamSize: 3, speakers: pair, initialEvents: [event(1), event(2)] }), 'text-uppercase text-bg-success')
  assert.equal(statusClass({ teamSize: 3, speakers: pair, initialEvents: [event(1)] }), 'text-uppercase not-viable-checkins-team')
})

test('copy lists absent individuals from partial teams and honours participant filters', async () => {
  const view = create({ speakers: [speaker(1), speaker(2)], adjudicators: [person(3, 'Adjudicator')], initialEvents: [event(1)] })
  assert.equal(view.absentParticipantsText.value, 'Adjudicator 3 (Adjudicator, UNI)\nSpeaker 2 (Speaker, Team A)')
  view.setListContext('filterByPresence', 'Present', true)
  assert.equal(view.absentParticipants.value.length, 2)
  view.setListContext('filterByType', 'Debaters', true)
  assert.equal(view.absentParticipantsText.value, 'Speaker 2 (Speaker, Team A)')
  view.setListContext('speakerGroupings', 'Speaker', true)
  assert.equal(view.absentParticipantsText.value, 'Speaker 2 (Speaker, Team A)')
  view.setListContext('filterByType', 'Breaking', true)
  assert.equal(view.absentParticipantsText.value, '')
  view.setListContext('filterByType', 'Adjudicators', true)
  let copied
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { clipboard: { writeText: async text => { copied = text } } } })
  await view.copyAbsentParticipants()
  assert.equal(copied, 'Adjudicator 3 (Adjudicator, UNI)')
  assert.equal(view.copyStatus.value, 'Copied absent participants.')
  globalThis.navigator.clipboard.writeText = async () => { throw new Error('Clipboard denied') }
  await view.copyAbsentParticipants()
  assert.equal(view.copyFallback.value, copied)
  assert.match(view.copyStatus.value, /Could not copy/)
})

test('hover refreshes Bootstrap cached tooltip text for the current participant', () => {
  const view = create()
  let content = 'Old adjudicator tooltip'
  const actions = []
  const element = {}
  const tooltip = {
    setContent(value) { content = value['.tooltip-inner'] },
    show() { actions.push('show') },
    hide() { actions.push('hide') },
  }
  globalThis.window = { bootstrap: { Tooltip: {
    getOrCreateInstance(target, options) {
      assert.equal(target, element)
      assert.equal(options.trigger, 'manual')
      return tooltip
    },
    getInstance(target) {
      assert.equal(target, element)
      return tooltip
    },
  } } }
  view.showEntityTooltip({ currentTarget: element }, speaker(1))
  assert.match(content, /a speaker from University/)
  assert.equal(actions.at(-1), 'show')
  view.hideEntityTooltip({ currentTarget: element })
  assert.equal(actions.at(-1), 'hide')
  delete globalThis.window
})


test('copy respects code names and hidden adjudicator institutions in either grouping', () => {
  const speakers = [speaker(1, 'University A', { team_code_name: 'Orion', team_real_name: 'University A' })]
  const adjudicators = [person(2, 'Adjudicator')]
  const coded = create({ teamCodes: true, speakers, adjudicators })
  for (const grouping of ['Team', 'Speaker']) {
    coded.setListContext('speakerGroupings', grouping, true)
    assert.equal(coded.absentParticipantsText.value, 'Adjudicator 2 (Adjudicator)\nSpeaker 1 (Speaker, Orion)')
  }
  coded.setNameDisplay(false)
  assert.equal(coded.absentParticipantsText.value, 'Adjudicator 2 (Adjudicator, UNI)\nSpeaker 1 (Speaker, University A)')
  const hidden = create({ showAdjudicatorInstitutions: false, speakers, adjudicators })
  assert.equal(hidden.absentParticipantsText.value, 'Adjudicator 2 (Adjudicator)\nSpeaker 1 (Speaker, University A)')
  hidden.setNameDisplay(true)
  hidden.setNameDisplay(false)
  assert.equal(hidden.absentParticipantsText.value, 'Adjudicator 2 (Adjudicator)\nSpeaker 1 (Speaker, University A)')
})


test('copy applies search to displayed team or person names and excludes present people', () => {
  const view = create({
    speakers: [speaker(1, 'Team A'), speaker(2, 'Team A'), speaker(3, 'Team B')],
    adjudicators: [person(4, 'Adjudicator')],
    initialEvents: [event(1)],
  })
  view.searchText.value = ' TEAM a '
  view.setListContext('filterByPresence', 'Present', true)
  assert.equal(view.absentParticipantsText.value, 'Speaker 2 (Speaker, Team A)')
  view.setListContext('speakerGroupings', 'Speaker', true)
  assert.equal(view.absentParticipants.value.length, 0)
  view.searchText.value = 'speaker'
  assert.equal(view.absentParticipantsText.value, 'Speaker 2 (Speaker, Team A)\nSpeaker 3 (Speaker, Team B)')
  view.searchText.value = 'adjudicator'
  assert.equal(view.absentParticipantsText.value, 'Adjudicator 4 (Adjudicator, UNI)')
  view.setListContext('filterByType', 'Debaters', true)
  assert.equal(view.absentParticipants.value.length, 0)
  view.searchText.value = ''
  assert.equal(view.absentParticipants.value.length, 2)

  const coded = create({ teamCodes: true, speakers: [speaker(5, 'University A', { team_code_name: 'Orion' })] })
  coded.searchText.value = 'university'
  assert.equal(coded.absentParticipants.value.length, 0)
  coded.searchText.value = 'orion'
  assert.equal(coded.absentParticipantsText.value, 'Speaker 5 (Speaker, Orion)')
})
