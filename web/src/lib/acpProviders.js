// ACP provider catalog comes from /api/acp-providers so the Web console never
// carries its own copy of the agent list (a backend registry entry is enough).

export async function fetchAcpProviders(api) {
  try {
    const data = await api.get('/api/acp-providers')
    return Array.isArray(data?.providers) ? data.providers : []
  } catch (error) {
    return []
  }
}

// Keep a configured provider visible even when a backend is older than the page
// (or the preset was removed): the select must never silently show the first
// option for a value the user already saved.
export function withCurrentProvider(providers, current) {
  const list = (Array.isArray(providers) ? providers : [])
    .filter(provider => provider && provider.id)
    .map(provider => ({ id: provider.id, label: provider.label || provider.id }))
  if (current && !list.some(provider => provider.id === current)) {
    list.push({ id: current, label: current })
  }
  return list
}
