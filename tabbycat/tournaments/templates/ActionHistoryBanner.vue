<script setup>
import { ref } from 'vue'
import { useDjangoI18n } from '../../templates/composables/useDjangoI18n.js'
import { useWebSocket } from '../../templates/composables/useWebSocket.js'

const props = defineProps({
  tournamentSlug: { type: String, required: true },
  refreshUrl: { type: String, required: true },
  actions: { type: Array, required: true },
})
const { gettext } = useDjangoI18n()
const available = ref(false)

useWebSocket({
  sockets: ['action_logs'],
  getPathAdditions (base, label) {
    const filters = new URLSearchParams(props.refreshUrl)
    const params = new URLSearchParams({ history: '1' })
    for (const key of ['type', 'agent', 'user']) {
      if (filters.get(key)) params.set(key, filters.get(key))
    }
    return `${base}${props.tournamentSlug}/${label}/?${params}`
  },
  handleSocketReceive (label, event) {
    if (event.type === 'history_update' && !props.actions.some(action => action.id === event.id)) {
      available.value = true
    }
  },
})
</script>

<template>
  <div role="status">
    <div
      v-if="available"
      class="alert alert-info mx-3 d-flex align-items-center justify-content-between"
    >
      {{ gettext('New actions available') }}
      <a
        class="alert-link ms-2"
        :href="refreshUrl"
      >{{ gettext('Show latest') }}</a>
    </div>
  </div>
</template>
