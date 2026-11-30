export function scheduleBackground(callback) {
  const controller = new AbortController()
  const run = () => {
    if (!controller.signal.aborted) callback()
  }
  if (typeof globalThis.scheduler?.postTask === 'function') {
    globalThis.scheduler.postTask(run, { priority: 'background', signal: controller.signal }).catch(() => {})
    return () => controller.abort()
  }
  const timer = setTimeout(run, 0)
  return () => clearTimeout(timer)
}
