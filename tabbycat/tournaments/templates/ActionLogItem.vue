<script setup>
import { computed } from 'vue'
import { useDjangoI18n } from '../../templates/composables/useDjangoI18n.js'

const props = defineProps({
  item: { type: Object, required: true },
})
const { gettext, tct } = useDjangoI18n()

const operations = {
  created: { label: gettext('Added'), badge: 'text-bg-success', count: n => tct('%s added', [n]) },
  updated: { label: gettext('Updated'), badge: 'text-bg-info', count: n => tct('%s updated', [n]) },
  deleted: { label: gettext('Deleted'), badge: 'text-bg-danger', count: n => tct('%s deleted', [n]) },
}

const summary = computed(() => Object.entries(operations).flatMap(([key, operation]) => {
  const count = props.item.items.filter(row => row.operation === key).length
  return count ? [operation.count(count)] : []
}).join(' · '))

const fields = computed(() => props.item.restricted ? [] : props.item.fields || [])
const changed = computed(() => tct('Changed %s', [fields.value.slice(0, 3).join(', ')]))
</script>

<template>
  <li class="list-group-item action-log-item">
    <div class="d-flex justify-content-between align-items-baseline">
      <div class="text-info">
        <strong>{{ item.user }}</strong>
        <span
          v-if="item.agent === 'a'"
          class="badge text-bg-light mx-1"
        >API</span>
        <span
          v-else-if="item.agent === 'd'"
          class="badge text-bg-light mx-1"
        >{{ gettext('Edit DB') }}</span>
        {{ item.type }}
        <span
          v-if="item.restricted"
          class="badge text-bg-secondary ms-1"
        >{{ gettext('Restricted') }}</span>
        <em v-if="!item.restricted && item.param">{{ item.param }}</em>
      </div>
      <span class="badge text-bg-light ms-2">{{ item.timestamp }}</span>
    </div>
    <details
      v-if="!item.restricted && item.items?.length"
      class="small mt-1"
    >
      <summary class="text-secondary">
        {{ summary }}
        <span class="text-primary ms-1">{{ gettext('Details') }}</span>
      </summary>
      <ul class="list-unstyled mb-0 mt-2 ps-2 border-start">
        <li
          v-for="(row, index) in item.items"
          :key="index"
          class="py-1"
        >
          <span
            class="badge me-1"
            :class="operations[row.operation].badge"
          >{{ operations[row.operation].label }}</span>
          {{ row.name }}
          <span
            v-if="row.fields.length"
            class="text-secondary"
          > · {{ row.fields.join(', ') }}</span>
        </li>
      </ul>
    </details>
    <details
      v-else-if="fields.length > 3"
      class="small text-secondary mt-1"
    >
      <summary>{{ changed }} {{ tct('and %s more', [fields.length - 3]) }}</summary>
      <div class="ps-3">
        {{ fields.slice(3).join(', ') }}
      </div>
    </details>
    <div
      v-else-if="fields.length"
      class="small text-secondary mt-1"
    >
      {{ changed }}
    </div>
  </li>
</template>

<style scoped>
.action-log-item {
  overflow-wrap: anywhere;
}

summary {
  cursor: pointer;
}
</style>
