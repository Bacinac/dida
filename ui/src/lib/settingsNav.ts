// The Settings area's information architecture: logical GROUPS, each rendered as a
// page with a horizontal tab bar (settings/+layout.svelte). The top sidebar shows
// the groups; a group's pages are its tabs — no more 13-link flat list.
//
// Per-tab visibility mirrors the main nav (+layout.svelte): `admin` = admin-only;
// `page` = a CONSUMER_PAGES key gated by allowed_pages (devices/adapters). A group
// is shown when ANY of its tabs is visible; its landing is the first visible tab.

import { resolve } from "$app/paths";
import type { ResolvedPathname } from "$app/types";
import type { MessageKey } from "#lib/i18n/index.js";

export interface SettingsTab { href: ResolvedPathname; key: MessageKey; admin?: boolean; page?: string }
export interface SettingsGroup { key: MessageKey; tabs: SettingsTab[] }

export const SETTINGS_GROUPS: readonly SettingsGroup[] = [
  {
    key: "nav.gDevices",
    tabs: [
      { href: resolve("/settings/devices"), key: "nav.devices", page: "devices" },
      { href: resolve("/settings/adapters"), key: "nav.adapters", page: "adapters" },
      { href: resolve("/settings/helpers"), key: "nav.helpers", admin: true },
      { href: resolve("/settings/scenes"), key: "nav.scenes", admin: true },
      { href: resolve("/settings/remote"), key: "nav.remote", admin: true },
    ],
  },
  {
    key: "nav.gSpace",
    tabs: [
      { href: resolve("/settings/floors"), key: "nav.floors", admin: true },
      { href: resolve("/settings/areas"), key: "nav.rooms", admin: true },
      { href: resolve("/settings/zones"), key: "nav.zones", admin: true },
    ],
  },
  {
    key: "nav.gUsers",
    tabs: [
      { href: resolve("/settings/users"), key: "nav.users", admin: true },
      { href: resolve("/settings/contacts"), key: "nav.contacts", admin: true },
    ],
  },
  {
    key: "nav.gData",
    tabs: [
      { href: resolve("/settings/retention"), key: "nav.retention", admin: true },
      { href: resolve("/settings/backup"), key: "nav.backup", admin: true },
      { href: resolve("/settings/commands"), key: "nav.commands", admin: true },
      { href: resolve("/settings/logs"), key: "nav.logs", admin: true },
    ],
  },
  {
    key: "nav.gSystem",
    tabs: [
      { href: resolve("/settings/system"), key: "nav.health", admin: true },
      { href: resolve("/settings/alerts"), key: "nav.alerts", admin: true },
      { href: resolve("/settings/network"), key: "nav.network", admin: true },
      { href: resolve("/settings/panel"), key: "nav.panel", admin: true },
      { href: resolve("/settings/keys"), key: "nav.keys", admin: true },
      { href: resolve("/settings/ai"), key: "nav.ai", admin: true },
      { href: resolve("/settings/translations"), key: "nav.translations", admin: true },
    ],
  },
];
