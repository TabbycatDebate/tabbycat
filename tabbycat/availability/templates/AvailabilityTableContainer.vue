<script setup>
import _ from 'lodash'
import { ref, toRef } from 'vue'
import CheckboxTablesContainer from '../../templates/tables/CheckboxTablesContainer.vue'
import { useDjangoI18n } from '../../templates/composables/useDjangoI18n.js'
import { useWebSocket } from '../../templates/composables/useWebSocket.js'

const props = defineProps({
  tablesData: Array,
  tournamentSlug: String,
  substantiveSpeakers: Number,
})

const { gettext } = useDjangoI18n()
const tablesData = ref(props.tablesData)
const table = tablesData.value[0]
const checkInColumn = table.head.findIndex(header => header.key === 'checked-in')
const isTeam = props.substantiveSpeakers != null

const memberTooltip = (member) => {
  let label
  if (isTeam) {
    label = member.time
      ? gettext('%(speaker)s checked in at %(time)s.')
      : gettext('%(speaker)s is missing.')
  } else if (member.time) {
    label = gettext('checked in at %(time)s')
  } else {
    label = member.identifier
      ? gettext('Not checked in (barcode %(barcode)s)')
      : gettext('Not checked in; no barcode assigned')
  }
  const values = { speaker: member.speaker, time: member.time, barcode: _.escape(member.identifier) }
  return label.replace(/%\((\w+)\)s/g, (placeholder, key) => values[key] ?? placeholder)
}

const updateTooltip = (cell) => {
  cell.tooltip = cell.members.map(memberTooltip).join(' ')
}

for (const row of table.data) {
  updateTooltip(row[checkInColumn])
}

const handleSocketReceive = (_socketLabel, payload) => {
  if (typeof payload?.created !== 'boolean' || !Array.isArray(payload.checkins)) {
    return
  }

  const changes = new Map(payload.checkins
    .filter(checkin => checkin.identifier)
    .map(checkin => [checkin.identifier, payload.created ? checkin.time : null]))

  for (const row of table.data) {
    const cell = row[checkInColumn]
    const changedMembers = cell.members.filter(member => changes.has(member.identifier))
    if (!changedMembers.length) {
      continue
    }

    for (const member of changedMembers) {
      member.time = changes.get(member.identifier)
    }

    const count = cell.members.filter(member => member.time).length
    const fullCheckIn = count >= (isTeam ? props.substantiveSpeakers : 1)
    const partialCheckIn = isTeam && count === props.substantiveSpeakers - 1
    cell.sort = fullCheckIn || partialCheckIn
    cell.icon = fullCheckIn ? 'check' : (partialCheckIn ? 'shuffle' : '')
    updateTooltip(cell)
    row[0].checked_in = cell.sort
  }
}

useWebSocket({
  sockets: ['checkins'],
  tournamentSlugForWSPath: toRef(props, 'tournamentSlug'),
  handleSocketReceive,
})
</script>

<template>
  <checkbox-tables-container :tables-data="tablesData" />
</template>
