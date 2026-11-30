import { afterEach, describe, expect, spyOn, test } from "bun:test";

import { resolveKuploySignIn } from "../services/auth/kuploy.ts";
import { hadSession } from "../lib/auth/events.ts";

const ENV = {
  LEARNHOUSE_KUPLOY_CLIENT_ID: "academy-sso",
  LEARNHOUSE_KUPLOY_CLIENT_SECRET: "s",
  LEARNHOUSE_KUPLOY_ISSUER: "https://cloud.example.com",
};
const set = (names) => {
  for (const name of Object.keys(ENV)) delete process.env[name];
  for (const name of names) process.env[name] = ENV[name];
};

describe("resolveKuploySignIn", () => {
  afterEach(() => set([]));

  test("offers the sign-in when all three are set", () => {
    set(Object.keys(ENV));
    expect(resolveKuploySignIn().configured).toBe(true);
  });

  test("offers nothing and names the secret when only it is missing", () => {
    set(["LEARNHOUSE_KUPLOY_CLIENT_ID", "LEARNHOUSE_KUPLOY_ISSUER"]);
    const warn = spyOn(console, "warn").mockImplementation(() => {});
    expect(resolveKuploySignIn().configured).toBe(false);
    expect(warn.mock.calls[0][0]).toContain("LEARNHOUSE_KUPLOY_CLIENT_SECRET");
    warn.mockRestore();
  });

  test("stays quiet when nothing is set", () => {
    set([]);
    const warn = spyOn(console, "warn").mockImplementation(() => {});
    expect(resolveKuploySignIn().configured).toBe(false);
    expect(warn).not.toHaveBeenCalled();
    warn.mockRestore();
  });
});

describe("hadSession", () => {
  test("a signed-out visitor has no session to expire", () => {
    expect(hadSession("", false)).toBe(false);
    expect(hadSession("theme=dark; NOT_LH_session=1", false)).toBe(false);
  });

  // document.cookie carries no Domain, so both ways the server writes it read the same.
  test("the marker cookie counts, wherever it sits", () => {
    expect(hadSession("LH_session=1", false)).toBe(true);
    expect(hadSession("theme=dark; LH_session=1", false)).toBe(true);
  });

  test("a token still held in the tab counts after the cookie ran out", () => {
    expect(hadSession("", true)).toBe(true);
  });
});
