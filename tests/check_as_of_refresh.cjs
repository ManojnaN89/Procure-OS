// A page left open overnight: AppConfig.refreshAsOf and keepFresh (ui/js/badges.js). Run: node --test tests/check_as_of_refresh.cjs
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "..", "ui", "js", "badges.js"), "utf8");

/** badges.js with a fake server whose business date is `server.asOf`; `server.reads` counts its answers. */
function load(server) {
  const API = { getSettings: async () => { server.reads += 1; return { as_of: server.asOf }; } };
  const run = vm.runInNewContext(`${source}\n({ AppConfig, businessToday })`, { API, Date, Intl, console, Promise });
  return run;
}
const at = (iso) => new Date(iso); // an instant; India's day is +05:30
const NIGHT = at("2026-12-15T10:00:00Z"); // 15 Dec 15:30 in India
const MORNING = at("2026-12-15T19:00:00Z"); // 16 Dec 00:30 in India

function fakePage() {
  const listeners = { doc: {}, win: {} };
  const doc = {
    visibilityState: "visible",
    activeElement: null,
    open: false,
    querySelector() { return this.open ? {} : null; },
    addEventListener(type, fn) { listeners.doc[type] = fn; },
  };
  const win = { addEventListener(type, fn) { listeners.win[type] = fn; } };
  return { doc, win, listeners };
}

test("the date held is kept while it is India's day and under 15 minutes old", async () => {
  const server = { asOf: "2026-12-15", reads: 0 };
  const { AppConfig } = load(server);
  AppConfig.asOf = "2026-12-15";
  AppConfig.asOfReadAt = NIGHT.getTime();
  assert.equal(await AppConfig.refreshAsOf(new Date(NIGHT.getTime() + 14 * 60 * 1000)), false);
  assert.equal(server.reads, 0);
});

test("a held date older than India's day is read again, and the change is reported", async () => {
  const server = { asOf: "2026-12-16", reads: 0 };
  const { AppConfig, businessToday } = load(server);
  AppConfig.asOf = "2026-12-15";
  AppConfig.asOfReadAt = NIGHT.getTime();
  assert.equal(await AppConfig.refreshAsOf(MORNING), true); // 00:30 India time on the 16th
  assert.equal(AppConfig.asOf, "2026-12-16");
  assert.equal(businessToday(), "2026-12-16");
  assert.equal(server.reads, 1);
});

test("a date over 15 minutes old is read again; the same date is no change", async () => {
  const server = { asOf: "2026-12-15", reads: 0 };
  const { AppConfig } = load(server);
  AppConfig.asOf = "2026-12-15";
  AppConfig.asOfReadAt = NIGHT.getTime();
  assert.equal(await AppConfig.refreshAsOf(new Date(NIGHT.getTime() + 16 * 60 * 1000)), false);
  assert.equal(server.reads, 1);
});

test("an unreachable server keeps the date held", async () => {
  const context = vm.runInNewContext(`${source}\n({ AppConfig })`, { API: { getSettings: async () => { throw new Error("down"); } }, Date, Intl, console, Promise });
  context.AppConfig.asOf = "2026-12-15";
  context.AppConfig.asOfReadAt = 0;
  assert.equal(await context.AppConfig.refreshAsOf(MORNING), false);
  assert.equal(context.AppConfig.asOf, "2026-12-15");
});

test("returning to the page on a new day redraws it once; a hidden page does nothing", async () => {
  const server = { asOf: "2026-12-16", reads: 0 };
  const { AppConfig } = load(server);
  AppConfig.asOf = "2026-12-15";
  AppConfig.asOfReadAt = Date.now() - 24 * 3600 * 1000;
  const page = fakePage();
  let redraws = 0;
  AppConfig.keepFresh(() => { redraws += 1; }, page);
  page.doc.visibilityState = "hidden";
  await page.listeners.doc.visibilitychange();
  assert.equal(server.reads, 0);
  page.doc.visibilityState = "visible";
  await Promise.all([page.listeners.doc.visibilitychange(), page.listeners.win.focus()]); // one return, both events
  assert.equal(redraws, 1);
  await page.listeners.win.focus();
  assert.equal(redraws, 1); // and a later return on the same day draws nothing
});

test("the screen is not redrawn while a form is filled or a dialog is open, and is once it is done", async () => {
  const server = { asOf: "2026-12-16", reads: 0 };
  const { AppConfig } = load(server);
  AppConfig.asOf = "2026-12-15";
  AppConfig.asOfReadAt = 0;
  const page = fakePage();
  let redraws = 0;
  AppConfig.keepFresh(() => { redraws += 1; }, page);
  page.doc.activeElement = { tagName: "INPUT" };
  await page.listeners.win.focus();
  assert.equal(redraws, 0);
  assert.equal(AppConfig.asOf, "2026-12-16"); // the date itself is already current
  page.doc.activeElement = null;
  page.doc.open = true;
  await page.listeners.win.focus();
  assert.equal(redraws, 0);
  page.doc.open = false;
  await page.listeners.win.focus();
  assert.equal(redraws, 1);
});
