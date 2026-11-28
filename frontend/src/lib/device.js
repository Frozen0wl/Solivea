/**
 * Anonymous device id: there are no accounts, so history and stats belong to this browser.
 * Created once and kept in localStorage; if storage is blocked, a per-tab id is used (nothing is saved).
 */
let fallback

export function getDeviceId() {
  try {
    let id = localStorage.getItem('solivea-device')
    if (!id) {
      id = crypto.randomUUID()
      localStorage.setItem('solivea-device', id)
    }
    return id
  } catch {
    fallback ??= crypto.randomUUID()
    return fallback
  }
}
