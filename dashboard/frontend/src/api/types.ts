import type { Guild as EngineGuild, SessionUser } from "../_engine/api/types";

// Shapes that are the same across the fleet live in the engine. Re-exported here
// so ImperialReminder's own modules keep importing their types from one place.
export type {
  Channel,
  FeatureState,
  FeatureStatus,
  PanelRole,
  Role,
} from "../_engine/api/types";
// Also needed in local scope below - a `export type {...}` re-export does not bind.
import type { FeatureStatus, PanelRole } from "../_engine/api/types";

/** The signed-in user, plus this dashboard's access flags.
 *  The panel is admin-only here, so settings access IS admin access. */
export interface User extends SessionUser {
  can_manage_any: boolean;
  can_access_admin_any: boolean;
  can_access_settings_any: boolean;
}

// The engine leaves panel_role optional because some dashboards omit it.
// ImperialReminder's /api/guilds always sends it, so narrow it back to required.
export interface Guild extends EngineGuild {
  panel_role: PanelRole;
}

/** One cooldown a bump bot offers, exactly as the in-Discord panel offers it. */
export interface BumpBotChoice {
  label: string;
  seconds: number;
}

export interface BumpBot {
  key: string;
  name: string;
  /** The cooldown used when a server has not chosen one. */
  default_cooldown?: number;
  /** Empty or one-item lists mean there is nothing to choose here. */
  choices?: BumpBotChoice[];
}

/** Per-guild bump configuration (mirrors the dashboard settings API).
 * Snowflake IDs are strings ('' = unset) - they exceed JS's safe-integer range. */
export interface PanelRolesConfig {
  admin_role_ids: string[];
}

/** Per-bot cooldown overrides, in seconds, keyed by bump-bot key. */
export type BotDelayConfig = Record<string, number>;

/** What a settings save answers: the saved config, plus what the bot lacks for what was
 *  saved (the engine's permission detail, or null). Never a refusal. */
export type SettingsSaveResult = GuildSettings & { permission_warnings?: unknown };

export interface GuildSettings {
  guild_id?: string;
  enabled_bots: string[];
  bump_channel: string;
  bump_role: string;
  timers_channel: string;
  timers_message: boolean;
  custom_message: string;
  roles?: PanelRolesConfig;
  bot_delay?: BotDelayConfig;
  panel_role?: PanelRole;
  [key: string]: unknown;
}

export type SettingsResponse = GuildSettings;

export interface SettingsPatch {
  bump_channel?: string;
  bump_role?: string;
  enabled_bots?: string[];
  timers_channel?: string;
  timers_message?: boolean;
  custom_message?: string;
  roles?: PanelRolesConfig;
  bot_delay?: BotDelayConfig;
}

/** One bump bot's live status within a guild. Unix timestamps in seconds. */
export interface BumpBotStatus {
  key: string;
  name: string;
  last_bump: number | null;
  cooldown: number;
  next_due: number | null;
  status: "ready" | "waiting";
  /** The bump timestamp the last delivered reminder covered (overview only). */
  reminded_for?: number | null;
}

/** A server shown in the privacy page's data-scope picker. `name` is null when
 * the record outlived the user's membership. */
export interface ScopeGuild {
  id: string;
  name: string | null;
  icon: string | null;
}

/** Result of erasing the signed-in user's records, keyed by collection. */
export interface DeleteUserDataResponse {
  user_id: string;
  guild_id: string | null;
  deleted: Record<string, number>;
}

/** How many records name the signed-in user, in the selected scope.
 *  A null count means that collection could not be read - render it as
 *  "could not be counted", never as zero. */
export interface UserDataSummary {
  user_id: string;
  guild_id: string | null;
  audit_log_entries: number | null;
}

export interface GuildBumpStats {
  guild_id: string;
  config_complete: boolean;
  enabled_count: number;
  /** Server's current unix time - anchor client countdowns to avoid clock skew. */
  server_time: number;
  bots: BumpBotStatus[];
}

// ── Guild overview (GET /api/guilds/{id}/overview) ────────────────────────
//
// Every section is independently nullable: the endpoint builds them
// concurrently and nulls out whichever one failed, so one broken collection
// cannot blank the page. Render each null as "could not be loaded", never as
// zero.

/** Live bump state. Extends the /bump-stats shape with the page's roll-ups. */
export interface BumpsOverview extends GuildBumpStats {
  ready_count: number;
  waiting_count: number;
  never_bumped: number;
  /** Soonest cooldown expiry across the enabled bots, unix seconds. */
  next_due: number | null;
  /** Most recent bump across the enabled bots, unix seconds. */
  last_bump: number | null;
  /** Bumps that are off cooldown with no reminder recorded against them. */
  reminders_pending: number;
  now: number;
}

/** What is configured. Snowflakes are strings, '' when unset. */
export interface SetupOverview {
  /** false when a custom message leaves out {bump_role}. */
  custom_message_pings: boolean;
  bump_channel: string;
  bump_role: string;
  timers_channel: string;
  timers_message: boolean;
  custom_message_set: boolean;
  custom_message_length: number;
  admin_role_count: number;
  enabled_bots: string[];
  supported_bots: BumpBot[];
  updated_at: string | null;
  created_at: string | null;
}

/** One day of the change trend. `date` is YYYY-MM-DD in UTC. */
export interface ChangePoint {
  date: string;
  changes: number;
}

export interface ChangeEntry {
  action: string;
  section: string;
  key: string;
  /** Display name of whoever made the change, or null when it was not recorded
   *  (or was redacted from the audit trail on request). */
  actor: string | null;
  at: string | null;
}

export interface ChangesOverview {
  total: number;
  total_30d: number;
  daily: ChangePoint[];
  recent: ChangeEntry[];
}

export interface GuildOverview {
  guild_id: string;
  server_time: number;
  features: FeatureStatus[];
  bumps: BumpsOverview | null;
  setup: SetupOverview | null;
  changes: ChangesOverview | null;
}

// ── Member tier (GET /api/guilds/{id}/member/*) ───────────────────────────
//
// What the server's bump reminder is doing FOR YOU. Fetched additively by the
// dashboard home: each one can fail on its own without costing the others, so
// every consumer treats a missing section as absent, not as empty.

/** Whether the signed-in member is one of the people the reminder pings. */
export interface MemberReminder {
  reminder_role_set: boolean;
  bump_channel_set: boolean;
  bots_tracked: number;
  /** null means "we could not confirm" - the roles lookup came back empty, and
   *  an empty answer cannot be told apart from a failed one. Never render it
   *  as "no". */
  you_will_be_pinged: boolean | null;
  /** pings_off: holds the role, but the custom message leaves the mention out. */
  status: "yes" | "no" | "no_role" | "pings_off" | "unknown";
}

// ── The member's whole server page (GET /api/guilds/{id}/my-bump-view) ────
//
// The dashboard is an admin tool. For somebody without panel access there are
// only two honest things to say about a server, and this one payload decides
// which: the bump countdowns, or that this place is for admins.

/** One enabled bump bot, as a member reads it. */
export interface MyBumpTimer {
  /** Display name of the listing service, e.g. "Disboard". */
  bot: string;
  ready_now: boolean;
  /** Unix seconds the cooldown ends. null whenever `ready_now` is true - there
   *  is no future moment to name for something already ready. */
  ready_at: number | null;
}

export interface MyBumpView {
  /** null means the roles lookup did not resolve. Render it as "we could not
   *  check", NEVER as "no" - telling somebody who does bump the server that
   *  there is nothing here for them is the one wrong answer this can give. */
  holds_bump_role: boolean | null;
  /** null means the timings could not be computed. Render as unknown, never as
   *  "no bots are tracked". An empty list is a real answer: none are. */
  timers: MyBumpTimer[] | null;
  /** Whether this server has a bump channel set (the reminder role is optional). */
  configured: boolean;
  /** false when a custom message leaves out {bump_role}, so reminders ping nobody. */
  pings_on: boolean;
  /** Server's current unix time - anchor countdowns to it, not the browser's
   *  clock, so a skewed local clock cannot make a bump look ready early. */
  server_time: number;
}

// ── Audit log (GET /api/guilds/{id}/audit-log) ────────────────────────────

/** One change, folded out of the three shapes the collection actually holds. */
export interface AuditLogRow {
  at: string | null;
  actor: string | null;
  actor_id: string | null;
  source: string;
  section: string;
  key: string;
  action: string;
  old_value: unknown;
  new_value: unknown;
  redacted: boolean;
}

export interface AuditLogSummary {
  total: number;
  window_days: number;
  total_window: number;
  newest: string | null;
}

export interface AuditLogPage {
  entries: AuditLogRow[];
  /** ISO timestamp to pass as `before` for the next page; null at the end. */
  next_cursor: string | null;
  /** First page only, and null when the counts themselves failed. */
  summary?: AuditLogSummary | null;
}

/** GET /api/staff/me - the session's fleet staff permissions; anyone holding none gets a 404, read as no permissions. */
export interface StaffMe {
  permissions: string[];
}

/* ── The staff dashboard ────────────────────────────────────────────────
 *
 * Any `reminder.*` staff permission opens the summary; only `reminder.stats`
 * opens the server list and the usage figures. Every figure is null while the
 * bot has not recorded it yet ("not known yet"), never a made-up zero. Nothing
 * here is about an individual member.
 */

/** One responsibility: something that needs a person. Only items the viewer holds. */
export interface StaffItem {
  id: string;
  label: string;
  /** How many are waiting; null when it could not be counted. */
  count: number | null;
  /** Where it is handled, as an app path. */
  path: string;
}

/** GET /api/staff/summary */
export interface StaffSummary {
  /** The viewer's own ImperialReminder staff permissions. */
  permissions: string[];
  /** Servers the bot is in. Null until the bot has filled its server list. */
  servers: number | null;
  /** Members across the servers whose member count is known. */
  members: number | null;
  /** How many servers `members` covers. */
  members_known_for: number | null;
  items: StaffItem[];
}

/** One server in GET /api/staff/servers - these fields and nothing else. */
export interface StaffServer {
  guild_id: string;
  name: string | null;
  icon_url: string | null;
  member_count: number | null;
  /** ISO-8601: when the bot first recorded this server. */
  first_seen_at: string | null;
  /** Uses in the last 30 days; null until any use is recorded. */
  usage_30d: number | null;
  /** Per-feature uses in the last 30 days (feature key -> count). */
  features_30d?: Record<string, number>;
}

export interface StaffServerList {
  servers: StaffServer[];
  /** Servers the bot has left (not listed). Null until the server list is filled. */
  left_count: number | null;
  /** Feature keys active in any server over the last 30 days. */
  available_features?: string[];
}

/** One command, button, or sub-metric, ranked by use. */
export interface UsageFeature {
  name: string;
  count: number;
  /** How many servers used it in the window. */
  servers: number;
}

/** One tracked feature rolled up across the window, with its sub-metrics. */
export interface FeatureUsage {
  key: string;
  total: number;
  /** How many servers used this feature in the window. */
  servers: number;
  metrics: UsageFeature[];
}

/** GET /api/staff/usage */
export interface StaffUsage {
  days: number;
  /** When narrowed to one feature, its key; otherwise null. */
  feature?: string | null;
  /** Null while the bot has not recorded any use yet; then every list is empty. */
  total: number | null;
  /** Present server count for adoption context ("used in X of Y servers"). */
  active_server_count?: number | null;
  /** Every day of the window, oldest first, zero days included. */
  daily: { date: string; total: number }[];
  features?: FeatureUsage[];
  commands: UsageFeature[];
  components: UsageFeature[];
  top_servers: { guild_id: string; name: string | null; total: number }[];
}

export type UsageWindowDays = 7 | 30 | 90;
