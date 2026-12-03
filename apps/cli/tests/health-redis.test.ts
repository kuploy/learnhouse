import { describe, it, expect, vi } from 'vitest'

// The command module pulls @clack/prompts in at import time; the helpers under
// test are pure, so the prompt surface is stubbed rather than exercised.
vi.mock('@clack/prompts', () => ({
  log: { error: () => {}, info: () => {}, success: () => {}, warn: () => {}, warning: () => {}, message: () => {}, step: () => {} },
  intro: () => {}, outro: () => {}, cancel: () => {}, note: () => {},
  spinner: () => ({ start: () => {}, stop: () => {}, message: () => {} }),
  isCancel: () => false,
}))

const { redisPingArgv, explainRedisPing, redactUrlPassword } = await import('../src/commands/health.js')

const CONN = 'redis://default:s3cr3t@redis:6379/0'

describe('redisPingArgv — the route the ping takes (#89)', () => {
  it('passes the connection string, so AUTH happens the way the API does', () => {
    // The whole of #89 is that the old check pinged with no credentials and
    // went green while the API was being refused. `-u <conn>` is what makes
    // the ping test the API's access rather than the container's own.
    expect(redisPingArgv(CONN)).toEqual(['redis-cli', '-u', CONN, 'ping'])
  })

  it('still pings when there is no connection string to use', () => {
    // A Redis answering nothing at all is worth saying even then. The line it
    // prints is the one pinned below, which claims nothing about credentials.
    expect(redisPingArgv(undefined)).toEqual(['redis-cli', 'ping'])
  })
})

describe('explainRedisPing — what the operator is told', () => {
  it('a PONG over the API credentials says that is what was tested', () => {
    const v = explainRedisPing('PONG', CONN)
    expect(v.ok).toBe(true)
    expect(v.message).toMatch(/credentials the API uses/)
  })

  it('a PONG with no credentials does NOT claim the API route was tested', () => {
    // Green while proving nothing about the API is the original pain. This row
    // fails if the two PONG branches are collapsed into one message.
    const v = explainRedisPing('PONG', undefined)
    expect(v.ok).toBe(true)
    expect(v.message).not.toMatch(/credentials the API uses/)
    expect(v.message).toMatch(/no credentials tested/)
  })

  it('NOAUTH reads as a refused credential, not as a dead Redis', () => {
    // Measured: redis-cli 8.2.2 against redis:7.2.3-alpine with requirepass
    // set and no password in the URL answers exactly this, on stdout, exit 0.
    const v = explainRedisPing('NOAUTH Authentication required.', 'redis://redis:6379/0')
    expect(v.ok).toBe(false)
    expect(v.message).toMatch(/requirepass/)
  })

  it('a wrong password reads the same way', () => {
    // Also measured, same setup, wrong password in the URL. Both lines come
    // back together, so the fixture is both of them.
    const v = explainRedisPing(
      'AUTH failed: WRONGPASS invalid username-password pair or user is disabled.\nNOAUTH Authentication required.',
      CONN,
    )
    expect(v.ok).toBe(false)
    expect(v.message).toMatch(/refused the credentials the API uses/)
    expect(v.message).toMatch(/requirepass/)
  })

  it('a server with no password that refuses an AUTH is named separately', () => {
    // Reachable only on an external Redis 5 or older: from Redis 6 the default
    // user is nopass and accepts any password, which I measured on the 7.2.3
    // image for redis-cli and redis-py both. So this row pins the string, and
    // claims nothing about the Redis that ships.
    const v = explainRedisPing('ERR Client sent AUTH, but no password is set', CONN)
    expect(v.ok).toBe(false)
    expect(v.message).toMatch(/no password set and the API sends one/)
  })

  it('an output it does not recognise is still reported, not swallowed', () => {
    const v = explainRedisPing('LOADING Redis is loading the dataset in memory', CONN)
    expect(v.ok).toBe(false)
    expect(v.message).toMatch(/LOADING/)
  })
})

describe('the password never reaches the operator’s screen', () => {
  it('a URL quoted back in an error is redacted', () => {
    const v = explainRedisPing(`Could not connect to ${CONN}`, CONN)
    expect(v.message).not.toContain('s3cr3t')
    expect(v.message).toContain('***')
  })

  it('a password holding a slash is redacted too', () => {
    // The axis here is the password's characters. `pa/ss` is invisible to the
    // URL-shape regex, which stops at the slash, so only the pass that reads
    // our own connection string can take it out. With an ordinary password the
    // regex covers for that pass and a row like this one proves nothing.
    const conn = 'redis://default:pa/ss@redis:6379/0'
    const v = explainRedisPing(`Could not connect to ${conn}`, conn)
    expect(v.message).not.toContain('pa/ss')
    expect(v.message).toContain('***')
  })

  it('a URL we were never given is redacted by shape alone', () => {
    // No connection string in hand, so the positional pass cannot fire.
    const out = redactUrlPassword('cannot parse redis://default:s3cr3t@redis:6379/0')
    expect(out).not.toContain('s3cr3t')
    expect(out).toContain('***')
  })
})
