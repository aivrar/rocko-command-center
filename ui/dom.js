/** Tiny DOM builders. All user text goes through text nodes, never markup parsing. */

export function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key === 'class') node.className = value;
    else if (key === 'value') node.value = value;
    else node.setAttribute(key, value === true ? '' : String(value));
  }
  node.append(...children.flat().filter((c) => c !== undefined && c !== null && c !== false));
  if (tag === 'select' && props.value !== undefined) node.value = props.value;
  return node;
}

export function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  node.append(...children);
  return node;
}

export const STATUSES = ['backlog', 'todo', 'in_progress', 'review', 'done', 'blocked'];
export const PRIORITIES = ['urgent', 'high', 'medium', 'low'];
export const LABELS = {
  backlog: 'Backlog', todo: 'To do', in_progress: 'In progress', review: 'In review',
  done: 'Done', blocked: 'Blocked', urgent: 'Urgent', high: 'High', medium: 'Medium', low: 'Low',
};

export function localDate(offsetDays = 0) {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export function shortDate(iso) {
  if (!iso) return '';
  return new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

export function options(values, labels = LABELS) {
  return values.map((value) => h('option', { value }, labels[value] ?? value));
}

export function field(label, control, wide = false) {
  return h('label', { class: wide ? 'field wide' : 'field' }, label, control);
}
