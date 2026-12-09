export function useCheckboxAutosave (ajaxSave) {
  const pendingSaves = new Map()

  return (key, url, payload, message) => {
    const send = () => {
      // Send the latest snapshot only after the previous request finishes.
      pendingSaves.set(key, null)
      const finish = () => {
        const next = pendingSaves.get(key)
        pendingSaves.delete(key)
        if (next) next()
      }
      ajaxSave(url, payload, message, finish, finish, null)
    }

    if (pendingSaves.has(key)) pendingSaves.set(key, send)
    else send()
  }
}
