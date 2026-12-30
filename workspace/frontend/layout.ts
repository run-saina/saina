import { Tab, Edge } from './data'

export type Group = { id: string; tabs: Tab[]; active: string }
export type Split = { id: string; axis: 'x' | 'y'; ratio: number; first: Layout; second: Layout }
export type Layout = Group | Split
export const id = () => crypto.randomUUID()
export const group = (tab: Tab): Group => ({ id: id(), tabs: [tab], active: tab.key })
export function leaves(tree: Layout): Group[] {
  return 'tabs' in tree ? [tree] : [...leaves(tree.first), ...leaves(tree.second)]
}
export function locate(tree: Layout, key: string) {
  return leaves(tree).find((p) => p.tabs.some((t) => t.key === key))
}
export function replace(tree: Layout, key: string, branch: Layout): Layout {
  if (tree.id === key) return branch
  if ('tabs' in tree) return tree
  return { ...tree, first: replace(tree.first, key, branch), second: replace(tree.second, key, branch) }
}
export function remove(tree: Layout, key: string): Layout | null {
  if ('tabs' in tree) {
    const index = tree.tabs.findIndex((t) => t.key === key)
    if (index < 0) return tree
    const tabs = tree.tabs.filter((t) => t.key !== key)
    return tabs.length
      ? {
          ...tree,
          tabs,
          active: tree.active === key ? tabs[Math.min(index, tabs.length - 1)].key : tree.active,
        }
      : null
  }
  const first = remove(tree.first, key),
    second = remove(tree.second, key)
  if (!first || !second) return first || second
  return { ...tree, first, second }
}
export function insert(tree: Layout, tab: Tab, pane: string, edge: Edge = 'center', before = ''): Layout {
  const home = locate(tree, tab.key)
  if (home?.id === pane && home.tabs.length === 1) return replace(tree, home.id, { ...home, tabs: [tab] })
  if (before === tab.key) return tree
  const base = remove(tree, tab.key)
  if (!base) return group(tab)
  const target = leaves(base).find((p) => p.id === pane) ?? leaves(base)[0]
  if (edge === 'center') {
    const tabs = [...target.tabs]
    const index = tabs.findIndex((t) => t.key === before)
    tabs.splice(index === -1 ? tabs.length : index, 0, tab)
    return replace(base, target.id, { ...target, tabs, active: tab.key })
  }
  const newGroup = group(tab)
  const left = edge === 'left' || edge === 'top'
  const axis = edge === 'left' || edge === 'right' ? 'x' : 'y'
  const split: Split = {
    id: id(),
    axis,
    ratio: 0.5,
    first: left ? newGroup : target,
    second: left ? target : newGroup,
  }
  // Equalize adjacent splits on this axis. Preserve unrelated panes and custom sizes.
  function place(t: Layout): Layout {
    if (t.id === target.id) return split
    if ('tabs' in t) return t
    const first = place(t.first),
      second = place(t.second)
    if (first === t.first && second === t.second) return t
    const next = { ...t, first, second }
    return t.axis === axis &&
      [first, second].some(
        (child) =>
          !('tabs' in child) &&
          child.axis === axis &&
          leaves(child).some((group) => group.id === newGroup.id),
      )
      ? balanced(next, axis)
      : next
  }
  return place(base)
}
export function select(tree: Layout, tab: Tab): Layout {
  const parent = locate(tree, tab.key)
  if (!parent) return tree
  return replace(tree, parent.id, {
    ...parent,
    active: tab.key,
    tabs: parent.tabs.map((t) => (t.key === tab.key ? { ...t, ...tab } : t)),
  })
}
export function filterTree(tree: Layout, keep: (t: Tab) => boolean): Layout | null {
  let result: Layout | null = tree
  for (const g of leaves(tree)) for (const t of g.tabs) if (!keep(t) && result) result = remove(result, t.key)
  return result
}
export function balanced(tree: Layout, axis?: Split['axis']): Layout {
  if ('tabs' in tree || (axis && axis !== tree.axis)) return tree
  const count = (t: Layout, axis: 'x' | 'y'): number =>
    'tabs' in t || axis !== t.axis ? 1 : count(t.first, axis) + count(t.second, axis)
  return {
    ...tree,
    ratio: count(tree.first, tree.axis) / count(tree, tree.axis),
    first: balanced(tree.first, axis),
    second: balanced(tree.second, axis),
  }
}
export function zone(e: { clientX: number; clientY: number }, el: HTMLElement): Edge {
  const r = el.getBoundingClientRect(),
    x = (e.clientX - r.left) / r.width,
    y = (e.clientY - r.top) / r.height
  if (x < 0.24) return 'left'
  if (x > 0.76) return 'right'
  if (y < 0.25) return 'top'
  if (y > 0.75) return 'bottom'
  return 'center'
}
