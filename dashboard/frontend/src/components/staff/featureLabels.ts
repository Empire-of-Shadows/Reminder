/*
 * The ONE place a recorded feature name becomes words a person reads.
 *
 * The bot records each slash command by its qualified name ("admin panel") and
 * each button or menu by a stable prefix of its id ("reminder:help:category");
 * the API hands those raw names over unchanged. Anything not listed here is
 * shown as its raw name, so a feature the bot starts counting tomorrow still
 * appears, just without a friendly label until one is added below.
 */

const COMMAND_LABELS: Record<string, string> = {
  help: "/help",
  privacy: "/privacy",
  "admin panel": "/admin panel",
};

const COMPONENT_LABELS: Record<string, string> = {
  "reminder:help:category": "Help topic menu",
  "reminder:help:close": "Help close button",
  "eos:privacy:close": "Privacy panel: close",
  "eos:privacy:scope": "Privacy panel: scope toggle",
  "eos:privacy:delete": "Privacy panel: delete data",
  "eos:privacy:toggle": "Privacy panel: toggle",
};

/** "panel_roles" -> "panel roles". */
function words(part: string): string {
  return part.replace(/[_-]+/g, " ").trim();
}

/** A readable label for a recorded command or button name; the raw name when unknown. */
export function featureLabel(name: string): string {
  const known = COMMAND_LABELS[name] ?? COMPONENT_LABELS[name];
  if (known) return known;
  // The admin panel's own buttons: eos:<module>:<action>.
  const panel = /^eos:([^:]+):([^:]+)$/.exec(name);
  if (panel) {
    const label = `${words(panel[1])} ${words(panel[2])}`.trim();
    return label ? `Admin panel: ${label}` : name;
  }
  return name;
}
