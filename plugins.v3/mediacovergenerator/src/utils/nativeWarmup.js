export async function getNativeWorkshopLoaders(api, pluginId, moduleUrl, signal) {
  const url = new URL('./remoteEntry.js', moduleUrl)
  const segments = url.pathname.split('/')
  if (segments[1] !== 'plugin-remote' || !segments[2] || !segments[3] || !api?.get) return []

  const remotes = await api.get('plugin/remotes', { params: { token: 'moviepilot' }, feedback: 'silent', signal })
  const descriptor = Array.isArray(remotes) && remotes.find(item => item?.id === pluginId)
  if (!descriptor || signal.aborted) return []
  const version = [descriptor.version, descriptor.bundle_hash].filter(Boolean).join('-')
  if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/.test(version) || version.endsWith('.') || version.includes('..')) return []

  segments[3] = version
  url.pathname = segments.join('/')
  let entry
  return ['./Config', './Page', './AppPage'].map(exposed => async () => {
    entry ??= await import(/* @vite-ignore */ url.href)
    await entry.get(exposed)
  })
}
