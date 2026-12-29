/**
 * Rank a broker's existing results. Membership, effect checks, fallback,
 * approvals and dispatch remain the responsibility of the calling broker.
 */
export function rankAllowedMediaTools(rows, query) {
  if (rows.length < 2 || !query.trim()) return rows;
  const split = text => String(text).toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  const stem = word => word.length > 3 && word.endsWith('s') && !word.endsWith('ss')
    && !word.endsWith('us') && !word.endsWith('is') ? word.slice(0, -1) : word;
  const ignore = new Set('a all an and are at by can do does for from has have i in is it me my of on please the these this to which with you'.split(' '));
  const actions = new Set('add cancel change clear create delete download edit grab import mark move pause put remove rename replace restart retry search send set start stop update'.split(' '));
  const words = split(query).filter(w => !ignore.has(w));
  if (!words.length) return rows;
  const terms = new Map(words.map(w => [stem(w), 1]));
  const change = actions.has(words[0]) && words[0] !== 'search';
  for (const group of [
    'movie film', 'lookup find search', 'subtitle caption', 'wanted missing',
    'history watched played playback', 'activity stream streaming watching',
    'recently recent new latest', 'space disk diskspace', 'download queue',
  ]) {
    const related = group.split(' ');
    if (related.some(w => terms.get(w) === 1)) {
      for (const w of related) if (!terms.has(w)) terms.set(w, 0.55);
    }
  }
  function score(tool) {
    const name = tool.name.split('.').at(-1);
    const keys = new Set(split(name).map(stem));
    const detail = new Set(split(tool.description || '').map(stem));
    const params = new Set(split(tool.signature || '').map(stem));
    let weight = 0;
    for (const [word, relevance] of terms) {
      const value = keys.has(word) ? 10 : detail.has(word) ? 4 : params.has(word) ? 2 : 0;
      weight += value * relevance;
    }
    if (tool.toolClass === 'read' && !change) weight += 9;
    if (change && name.startsWith(words[0] + '_')) weight += 12;
    if (name === query.trim().toLowerCase() || tool.name === query.trim().toLowerCase()) weight += 100;
    return weight - keys.size;
  }
  return rows.map(row => ({ row, score: score(row) }))
    .sort((a, b) => b.score - a.score).map(item => item.row);
}
