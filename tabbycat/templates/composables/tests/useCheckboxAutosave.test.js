import assert from 'node:assert/strict'
import { test } from 'node:test'
import { useCheckboxAutosave } from '../useCheckboxAutosave.js'

for (const completion of ['success', 'failure']) {
  test(`sends the latest checkbox snapshot after the previous save ends in ${completion}`, () => {
    const requests = []
    const queueSave = useCheckboxAutosave((_url, payload, _message, success, failure) => {
      requests.push({ payload, success, failure })
    })

    queueSave(0, '/save', { checked: true }, 'Saving checks')
    queueSave(0, '/save', { checked: false }, 'Saving checks')
    assert.equal(requests.length, 1)
    assert.deepEqual(requests[0].payload, { checked: true })

    requests[0][completion]()
    assert.equal(requests.length, 2)
    assert.deepEqual(requests[1].payload, { checked: false })
  })
}
