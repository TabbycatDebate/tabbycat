<script setup>
import _ from 'lodash'
import { useAjax } from '../composables/useAjax.js'
import { useCheckboxAutosave } from '../composables/useCheckboxAutosave.js'

const props = defineProps({
  cellData: Object,
})

const emit = defineEmits(['toggle-checked', 'update-sort'])

const { ajaxSave } = useAjax()
const queueSave = useCheckboxAutosave(ajaxSave)

const checkUpdate = (newChecked, notify = true) => {
  if (props.cellData.disabled) {
    return
  }
  const cd = props.cellData
  cd.checked = newChecked
  cd.sort = newChecked

  if (props.cellData.noSave) {
    return
  }

  if (_.isUndefined(props.cellData.saveURL)) {
    if (notify) emit('toggle-checked', cd)
  } else {
    const message = `${cd.id}'s ${cd.type} status as ${newChecked}`
    const payload = { id: cd.id }
    payload[cd.type] = newChecked
    queueSave(cd, cd.saveURL, payload, message)
  }
  emit('update-sort', { id: cd.id, sort: newChecked })
}
defineExpose({ checkUpdate })
</script>

<template>
  <td :class="cellData.class ? cellData.class : null">
    <span
      v-if="cellData.sort"
      hidden
    >
      {{ cellData.checked }}
    </span>
    <div class="table-check">
      <input
        :checked="cellData.checked"
        :disabled="cellData.disabled"
        :title="cellData.disabled ? cellData.disabledTooltip : null"
        type="checkbox"
        class="form-check-input position-static"
        :name="cellData.name"
        :value="cellData.value"
        :aria-label="cellData.label"
        @change="checkUpdate($event.target.checked)"
      >
    </div>
  </td>
</template>
