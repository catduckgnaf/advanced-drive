export const MAX_NAME = 40   // the sidebar name, as the backend cuts it

// The settings endpoint accepts a partial settings object, leaving roots and unknown keys intact.
export function settingsDraft(settings = {}) {
  return {
    max_entries: String(settings.max_entries ?? 2000),
    trash_days: String(settings.trash_days ?? 30),
    default_mode: settings.default_mode === 'write' ? 'write' : 'read',
    sidebar_name: String(settings.sidebar_name ?? ''),
    shared_settings: settings.shared_settings === true,
    single_click_files: settings.single_click_files === true,
    single_click_folders: settings.single_click_folders === true,
    generated_files: JSON.stringify(settings.generated_files ?? {}, null, 2)
  }
}

// `stored` is the draft as it was loaded. The name and the default access are sent only when they were changed, so
// turning sharing off never copies the root profile's default access into this profile.
export function settingsPatch(draft, sharedReadonly = false, stored = {}) {
  const integer = (value, name, min, max) => {
    if (!/^\d+$/.test(value) || Number(value) < min || Number(value) > max)
      throw new Error(`${name} must be an integer from ${min} to ${max}.`)
    return Number(value)
  }
  let generated
  try { generated = JSON.parse(draft.generated_files) } catch { throw new Error('Generated files must be a JSON object.') }
  if (!generated || Array.isArray(generated) || typeof generated !== 'object' ||
      Object.values(generated).some(v => typeof v !== 'string'))
    throw new Error('Generated files must be a JSON object mapping file names to descriptions.')
  if (!['read', 'write'].includes(draft.default_mode)) throw new Error('Default access must be read-only or read/write.')
  const patch = { shared_settings: draft.shared_settings,
    single_click_files: draft.single_click_files, single_click_folders: draft.single_click_folders,
    generated_files: generated }
  if (draft.sidebar_name !== stored.sidebar_name) patch.sidebar_name = draft.sidebar_name.trim().slice(0, MAX_NAME)
  if (!(sharedReadonly && draft.shared_settings)) {
    if (draft.default_mode !== stored.default_mode) patch.default_mode = draft.default_mode
    patch.max_entries = integer(draft.max_entries, 'Maximum entries', 50, 20000)
    patch.trash_days = integer(draft.trash_days, 'Trash days', 1, 365)
  }
  return patch
}

// Freeze derived identities before a reorder or label edit can change them.
export function stabilizeLocations(roots, keys) {
  if (roots.length !== keys.length || keys.some(k => typeof k !== 'string' || !k))
    throw new Error('Some locations are invalid. Correct the configuration before editing locations here.')
  return roots.map((root, i) => {
    const item = typeof root === 'string' ? { path: root } : { ...root }
    if (item.key) {
      const slug = String(item.key).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'drive'
      const collisionKey = typeof item.key === 'string' && /^[a-z0-9][a-z0-9-]{39}-(?:[2-9]|[1-9][0-9]+)$/.test(item.key)
      if ((collisionKey ? item.key : slug.slice(0, 40)) !== keys[i])
        throw new Error('Some location keys are ambiguous. Correct the configuration before editing locations here.')
    } else {
      item.key = keys[i]
    }
    return item
  })
}

// Update only fields exposed by the editor, retaining all other configuration.
export function editLocation(original, changes, platform) {
  const result = typeof original === 'string'
    ? { path: original, mode: 'read' }
    : original ? { ...original } : { mode: 'read' }
  for (const field of ['label', 'path', 'type', 'mode', 'allow_mount_writes']) {
    if (Object.hasOwn(changes, field)) result[field] = changes[field]
  }
  if (Object.hasOwn(changes, 'localPath')) {
    const previous = original?.local
    const local = typeof previous === 'string'
      ? Object.fromEntries(['windows', 'macos', 'linux'].map(os => [os, previous]))
      : { ...(previous || {}) }
    const current = local[platform]
    const mapping = typeof current === 'string' ? { '': current } : { ...(current || {}) }
    if (changes.localPath) mapping[''] = changes.localPath
    else delete mapping['']
    if (Object.keys(mapping).length) local[platform] = mapping
    else delete local[platform]
    result.local = local
  }
  return result
}

export function shouldActivate(settings, directory, clickCount) {
  return clickCount === 1 && (directory ? settings.single_click_folders === true : settings.single_click_files === true)
}
