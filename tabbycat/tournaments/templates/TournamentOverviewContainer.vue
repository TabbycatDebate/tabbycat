<script setup>
import _ from 'lodash'

import { computed, defineAsyncComponent, ref, toRef } from 'vue'
import SvgIcon from '../../templates/components/SvgIcon.vue'
import UpdatesList from '../../templates/graphs/UpdatesList.vue'
import { useWebSocket } from '../../templates/composables/useWebSocket.js'
import { useDjangoI18n } from '../../templates/composables/useDjangoI18n.js'

const BallotsGraph = defineAsyncComponent(() => import('../../templates/graphs/BallotsGraph.vue'))

const props = defineProps({
  tournamentSlug: String,
  totalDebates: Number,
  initialActions: Array,
  scheduleEvents: Array,
  scheduleUrl: String,
  initialGraphData: Array,
  permissions: Object,
})

const { gettext } = useDjangoI18n()

const actionLogs = ref(props.initialActions)
const ballotStatuses = ref(props.initialGraphData)

const tournamentSlugForWSPath = toRef(props, 'tournamentSlug')

const sockets = computed(() => {
  const s = []
  if (props.permissions.actionlog) {
    s.push('action_logs')
  }
  if (props.permissions.graph) {
    s.push('ballot_statuses')
  }
  return s
})

const handleSocketReceive = (socketLabel, payload) => {
  const data = payload.data
  if (socketLabel === 'ballot_statuses') {
    ballotStatuses.value.push(data)
    return
  }
  const duplicateIndex = _.findIndex(actionLogs.value, i => i.id === data.id)
  if (duplicateIndex !== -1) {
    actionLogs.value[duplicateIndex] = data
  } else {
    actionLogs.value.unshift(data)
    if (actionLogs.value.length >= 15) {
      actionLogs.value.pop()
    }
  }
}

useWebSocket({
  sockets: sockets.value,
  tournamentSlugForWSPath,
  handleSocketReceive,
})
</script>

<template>
  <div>
    <div
      v-if="totalDebates > 0"
      class="row"
    >
      <div class="col">
        <div class="card mt-3">
          <div class="card-body">
            <h5 class="mb-0 text-center">
              {{ gettext('Ballots Status') }}
            </h5>
          </div>
          <ul class="list-group list-group-flush">
            <li
              v-if="permissions.graph"
              class="list-group-item text-secondary px-2"
            >
              <ballots-graph
                :graph-data="ballotStatuses"
                :total-debates="totalDebates"
              />
            </li>
            <li
              v-else
              class="list-group-item text-secondary text-center"
            >
              {{ gettext('No Results Yet') }}
            </li>
          </ul>
        </div>
      </div>
    </div>

    <div class="row">
      <div class="col mt-3">
        <div class="card">
          <div class="card-body">
            <h5 class="mb-0">
              {{ gettext('Latest Actions') }}
            </h5>
          </div>
          <ul
            v-if="permissions.actionlog"
            class="list-group list-group-flush"
          >
            <updates-list
              v-for="action in actionLogs"
              :key="action.id"
              :item="action"
            />
          </ul>
          <ul
            v-else
            class="list-group list-group-flush"
          >
            <li class="list-group-item text-secondary">
              {{ gettext('No Actions Yet') }}
            </li>
          </ul>
        </div>
      </div>

      <div class="col mt-3">
        <div class="card">
          <div class="card-body">
            <h5 class="mb-0">
              {{ gettext("Today's Schedule") }}
            </h5>
          </div>
          <div
            v-if="permissions.schedule"
            class="list-group list-group-flush"
          >
            <div
              v-for="event in scheduleEvents"
              :key="event.id"
              class="list-group-item text-info"
            >
              <strong class="pe-1">
                {{ event.start }}<template v-if="event.end"> – {{ event.end }}</template>
              </strong>
              <span
                v-if="event.round"
                class="badge text-bg-secondary me-1"
                :title="event.round.name"
              >{{ event.round.abbreviation }}</span>
              {{ event.title }}
            </div>
            <div
              v-if="scheduleEvents.length === 0"
              class="list-group-item text-secondary"
            >
              {{ gettext('No Events Scheduled Today') }}
            </div>
            <a
              :href="scheduleUrl"
              class="list-group-item list-group-item-action text-primary d-flex justify-content-between align-items-center"
            >
              <span>
                <svg-icon
                  name="clock"
                  class="me-1"
                />
                {{ permissions.editSchedule ? gettext('Edit Schedule') : gettext('View Schedule') }}
              </span>
              <svg-icon name="chevron-right" />
            </a>
          </div>
          <ul
            v-else
            class="list-group list-group-flush"
          >
            <li class="list-group-item text-secondary">
              {{ gettext('No Events Scheduled Today') }}
            </li>
          </ul>
        </div>
      </div>
    </div>
  </div>
</template>
