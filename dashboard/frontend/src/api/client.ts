import type {
  User,
  Guild,
  Channel,
  Role,
  AuditLogPage,
  BumpBot,
  SettingsResponse,
  SettingsPatch,
  SettingsSaveResult,
  GuildSettings,
  GuildBumpStats,
  GuildOverview,
  MemberReminder,
  MyBumpView,
  ScopeGuild,
  DeleteUserDataResponse,
  UserDataSummary,
  StaffMe,
  StaffServerList,
  StaffSummary,
  StaffUsage,
  UsageWindowDays,
} from "./types";
import { apiFetch, apiUrl, discordLoginUrl } from "../_engine/api/http";
import type { CreateAbilities } from "../_engine/components/settings/create";

// Re-export the shared transport surface so pages keep importing from "./api/client".
export {
  UnauthorizedError,
  ApiError,
  TimeoutError,
  discordLoginUrl,
  logout,
} from "../_engine/api/http";

export const api = {
  // suppressAuthHandler: the "am I logged in?" probe. Public pages (privacy)
  // call this to show login state - a 401 there is a valid answer, not a
  // session expiry, and must not bounce the visitor to /login.
  me: () => apiFetch<User>("/api/me", { suppressAuthHandler: true }),
  guilds: () => apiFetch<Guild[]>("/api/guilds"),
  botInviteUrl: () => apiFetch<{ url: string | null }>("/api/bot-invite-url"),
  bumpBots: () => apiFetch<BumpBot[]>("/api/bump-bots"),

  getChannels: (guildId: string) =>
    apiFetch<Channel[]>(`/api/guilds/${guildId}/channels`),
  getRoles: (guildId: string) =>
    apiFetch<Role[]>(`/api/guilds/${guildId}/roles`),
  getCreateAbilities: (guildId: string) =>
    apiFetch<CreateAbilities>(`/api/guilds/${guildId}/create-abilities`),
  /** `mentionable` is for a role the bot is going to ping. */
  createRole: (guildId: string, name: string, mentionable: boolean) =>
    apiFetch<Role>(`/api/guilds/${guildId}/roles`, {
      method: "POST",
      body: JSON.stringify({ name, mentionable }),
    }),
  createChannel: (guildId: string, name: string, kind: string, parentId: string | null) =>
    apiFetch<Channel>(`/api/guilds/${guildId}/channels`, {
      method: "POST",
      body: JSON.stringify({ name, kind, parent_id: parentId }),
    }),

  settings: (guildId: string) =>
    apiFetch<SettingsResponse>(`/api/guilds/${guildId}/settings`),
  saveSettings: (guildId: string, patch: SettingsPatch) =>
    apiFetch<SettingsSaveResult>(`/api/guilds/${guildId}/settings`, {
      method: "PUT",
      body: JSON.stringify(patch),
    }),

  // Everything the dashboard home renders for one server, in one round trip.
  guildOverview: (guildId: string) =>
    apiFetch<GuildOverview>(`/api/guilds/${guildId}/overview`),

  // The bump half of the overview on its own. Kept as a public endpoint - the
  // home page now reads it through /overview, so nothing in the SPA calls this.
  guildBumpStats: (guildId: string) =>
    apiFetch<GuildBumpStats>(`/api/guilds/${guildId}/bump-stats`),

  // Member tier - gated on being IN the server, not on managing it. Each is
  // fetched on its own so one failure never blanks the others.
  memberBumps: (guildId: string) =>
    apiFetch<GuildBumpStats>(`/api/guilds/${guildId}/member/bumps`),
  memberReminder: (guildId: string) =>
    apiFetch<MemberReminder>(`/api/guilds/${guildId}/member/reminder`),

  // The whole member composition in one call - the server page uses this
  // instead of the two above when the reader has no panel access.
  myBumpView: (guildId: string) =>
    apiFetch<MyBumpView>(`/api/guilds/${guildId}/my-bump-view`),

  // Change history, newest first. `before` is the previous page's next_cursor.
  auditLog: (guildId: string, before?: string | null, limit = 50) =>
    apiFetch<AuditLogPage>(
      `/api/guilds/${guildId}/audit-log?limit=${limit}` +
        (before ? `&before=${encodeURIComponent(before)}` : ""),
    ),

  // Privacy page (mirrors TheHost's /api/user/* surface).
  userGuilds: (withData = false) =>
    apiFetch<ScopeGuild[]>(`/api/user/guilds${withData ? "?with_data=true" : ""}`),
  userDataSummary: (guildId?: string | null) =>
    apiFetch<UserDataSummary>(
      guildId
        ? `/api/user/data/summary?guild_id=${encodeURIComponent(guildId)}`
        : "/api/user/data/summary",
    ),
  exportUserDataUrl: (guildId?: string | null) =>
    apiUrl(
      guildId
        ? `/api/user/data/export?guild_id=${encodeURIComponent(guildId)}`
        : "/api/user/data/export",
    ),
  deleteUserData: (guildId?: string | null) =>
    apiFetch<DeleteUserDataResponse>("/api/user/data", {
      method: "DELETE",
      body: JSON.stringify({ confirm: true, guild_id: guildId ?? null }),
    }),

  /* The staff dashboard. The summary answers any ImperialReminder staff member;
   * the server list and usage answer only `reminder.stats`. All three are 404
   * for everyone else. */
  staffSummary: () => apiFetch<StaffSummary>("/api/staff/summary"),
  staffServers: () => apiFetch<StaffServerList>("/api/staff/servers"),
  /** Omit the server to count across every server. */
  staffUsage: (days: UsageWindowDays, guildId?: string | null, feature?: string | null) => {
    const params = new URLSearchParams();
    params.set("days", String(days));
    if (guildId) params.set("guild_id", guildId);
    if (feature) params.set("feature", feature);
    return apiFetch<StaffUsage>(`/api/staff/usage?${params.toString()}`);
  },
};

/** The staff permission that opens server-level figures: the server list and usage. */
export const STAFF_STATS_PERMISSION = "reminder.stats";

/** True when any of `permissions` is one of ImperialReminder's (the Staff page opens). */
export function isReminderStaff(permissions: string[]): boolean {
  return permissions.some((p) => p.startsWith("reminder."));
}

let staffPermissionsRequest: Promise<string[]> | null = null;

/**
 * The signed-in user's staff permissions, asked for once per page load and
 * shared by every caller (the header asks on every page). Anyone who is not
 * staff, and any failure, reads as no permissions: the link stays hidden, and
 * the server refuses the staff routes regardless of what this says.
 *
 * suppressAuthHandler: a 401 here means "not signed in", which the page itself
 * handles; it must not bounce the visitor to /login.
 */
export function staffPermissions(): Promise<string[]> {
  if (!staffPermissionsRequest) {
    staffPermissionsRequest = apiFetch<StaffMe>("/api/staff/me", { suppressAuthHandler: true })
      .then((r) => (Array.isArray(r.permissions) ? r.permissions : []))
      .catch(() => {
        // Not cached on failure, so a later page can ask again.
        staffPermissionsRequest = null;
        return [];
      });
  }
  return staffPermissionsRequest;
}

/**
 * The sign-in link that brings the visitor back to `path` on this dashboard.
 *
 * The server's redirect allowlist is anchored on `^https?://` and silently replaces
 * a bare path with the default home, so the return address is sent ABSOLUTE. Only a
 * path on this same site is honoured, and never /login itself, so the parameter
 * cannot become an open redirect.
 */
export function signInUrl(path: string | null | undefined): string {
  if (!path || !path.startsWith("/") || path.startsWith("//") || path.startsWith("/\\")) {
    return discordLoginUrl();
  }
  try {
    const url = new URL(path, window.location.origin);
    if (url.origin !== window.location.origin || url.pathname === "/login") {
      return discordLoginUrl();
    }
    return discordLoginUrl(url.href);
  } catch {
    return discordLoginUrl();
  }
}

/** Build the bot-invite link for a specific guild (explicit click, no popup). */
export function inviteLink(baseUrl: string, guildId: string): string {
  return `${baseUrl}&guild_id=${guildId}`;
}

/** How many servers track each bump bot. Counts only - nothing identifies a server. */
export interface PublicBotCount {
  key: string;
  name: string;
  servers: number;
}

export interface PublicStats {
  servers: number;
  bots_tracked: number;
  /** Servers with a bump channel AND at least one bot chosen (the role is optional).
   *  Optional so a cached older payload from before this field still renders. */
  servers_ready?: number;
  per_bot?: PublicBotCount[];
}

export async function fetchPublicStats(): Promise<PublicStats | null> {
  try {
    const resp = await fetch(apiUrl("/api/stats/public"), { credentials: "omit" });
    if (!resp.ok) return null;
    return (await resp.json()) as PublicStats;
  } catch {
    return null;
  }
}
