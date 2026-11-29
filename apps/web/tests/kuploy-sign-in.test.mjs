import { afterEach, describe, expect, spyOn, test } from "bun:test";

import { resolveKuploySignIn } from "../services/auth/kuploy.ts";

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
