import { describe, it, expect, vi } from 'vitest'
import fs from 'fs'
import os from 'os'
import path from 'path'

// The command module pulls @clack/prompts in at import time; the helpers under
// test are pure, so the prompt surface is stubbed rather than exercised.
vi.mock('@clack/prompts', () => ({
  log: { error: () => {}, info: () => {}, success: () => {}, warn: () => {}, warning: () => {}, message: () => {}, step: () => {} },
  intro: () => {}, outro: () => {}, cancel: () => {}, note: () => {},
  spinner: () => ({ start: () => {}, stop: () => {}, message: () => {} }),
  isCancel: () => false,
}))

// `healthCommand` is driven for real below, so the two services it reaches
// for are mocked at the module boundary. `readEnvVar` is NOT mocked: it reads
// a real `.env` from a temp dir, which is the half of the wire being pinned.
const execCalls: Array<{ container: string; args: string[] }> = []
let installDir = ''

vi.mock('../src/services/config-store.js', () => ({
  findInstallDir: () => installDir,
  readConfig: () => ({ deploymentId: 'dep1', installDir, domain: 'example.test', httpPort: 80, useHttps: false }),
}))

vi.mock('../src/services/docker.js', () => ({
  autoDetectDeploymentId: () => 'dep1',
  dockerExec: () => 'ok',
  dockerExecArgs: (container: string, args: string[]) => {
    execCalls.push({ container, args })
    return 'PONG'
  },
  dockerStats: () => '',
  dockerStatsForContainers: () => '',
  getDockerDiskUsage: () => '',
  isContainerRunning: () => true,
  listDeploymentContainers: () => [],
}))

const { redisPingArgv, explainRedisPing, redactUrlPassword, connStringPassword, healthCommand } = await import('../src/commands/health.js')

const CONN = 'redis://default:s3cr3t@redis:6379/0'

describe('redisPingArgv — the route the ping takes (#89)', () => {
  it('passes the connection string, so AUTH happens the way the API does', () => {
    // The old check pinged with no credentials. On a Redis with a
    // `requirepass` that answers NOAUTH whatever the API's own password is,
    // so the check went red on a correct password and red on a wrong one.
    // `-u <conn>` is what lets the two be told apart.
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
    // fails if the PONG branches are collapsed into one message.
    const v = explainRedisPing('PONG', undefined)
    expect(v.ok).toBe(true)
    expect(v.message).not.toMatch(/credentials the API uses/)
    expect(v.message).toMatch(/no credentials tested/)
  })

  it('a PONG on the string setup actually writes claims no password was tested', () => {
    // THE blocker a review of this branch found. `setup` writes
    // `redis://redis:6379/learnhouse` (templates/env.ts) against a Redis with
    // no requirepass (templates/docker-compose.ts). With the old
    // `Boolean(connString)` test, every shipped install was told its
    // credentials had been checked when none were ever sent.
    const v = explainRedisPing('PONG', 'redis://redis:6379/learnhouse')
    expect(v.ok).toBe(true)
    expect(v.message).not.toMatch(/credentials the API uses/)
    expect(v.message).toMatch(/no password tested/)
  })

  it('the EE string is the same case', () => {
    // templates/ee.ts writes this one. Same shape, different database index,
    // so a fix keyed to the literal above would miss it.
    const v = explainRedisPing('PONG', 'redis://redis:6379/0')
    expect(v.message).not.toMatch(/credentials the API uses/)
  })

  it('a refusal when no password was sent does not claim one was refused', () => {
    // Measured: a bare ping and a wrong password BOTH put
    // `NOAUTH Authentication required.` on stdout. So the text cannot say
    // which happened -- only whether we sent a password can.
    const v = explainRedisPing('NOAUTH Authentication required.', 'redis://redis:6379/learnhouse')
    expect(v.ok).toBe(false)
    expect(v.message).not.toMatch(/refused the credentials the API uses/)
    expect(v.message).toMatch(/sent none/)
  })

  it('NOAUTH reads as a refused credential, not as a dead Redis', () => {
    // Measured: redis-cli 8.2.2 against redis:7.2.3-alpine with requirepass
    // set, exactly this on stdout, exit 0. The string here carries a password,
    // so this is the refusal of a credential we did send.
    const v = explainRedisPing('NOAUTH Authentication required.', CONN)
    expect(v.ok).toBe(false)
    expect(v.message).toMatch(/refused the credentials the API uses/)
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

describe('connStringPassword — the one question every claim rests on', () => {
  it('reads a password out of a URL that has one', () => {
    expect(connStringPassword(CONN)).toBe('s3cr3t')
  })

  it('a password holding a slash comes back whole', () => {
    expect(connStringPassword('redis://default:pa/ss@redis:6379/0')).toBe('pa/ss')
  })

  it('what setup writes has none', () => {
    expect(connStringPassword('redis://redis:6379/learnhouse')).toBeUndefined()
    expect(connStringPassword('redis://redis:6379/0')).toBeUndefined()
  })

  it('no string at all has none', () => {
    expect(connStringPassword(undefined)).toBeUndefined()
  })
})

describe('redaction leaves the diagnostic readable', () => {
  // The operator gets one line. Replacing the password wherever it appeared
  // destroyed that line whenever the password was short or portlike.
  it('a one-character password does not eat the message', () => {
    const out = redactUrlPassword('Error 61 connecting to redis:6379', 'redis://default:e@redis:6379/0')
    expect(out).toBe('Error 61 connecting to redis:6379')
  })

  it('a password that looks like the port leaves the port alone', () => {
    const out = redactUrlPassword('Error 61 connecting to redis:6379', 'redis://default:6379@redis:6379/0')
    expect(out).toContain('redis:6379')
  })
})

describe('the health command actually sends the credentials (#89 at its call site)', () => {
  // A review of this branch planted `redisPingArgv(connString)` ->
  // `redisPingArgv(undefined)` at the call site and the whole suite stayed
  // green: every row above calls the helpers directly, so #89 could be
  // reverted where it is applied. These rows run `healthCommand` and read the
  // argv that reached docker.
  async function runWith(envLine: string): Promise<string[]> {
    execCalls.length = 0
    installDir = fs.mkdtempSync(path.join(os.tmpdir(), 'lh-health-'))
    fs.writeFileSync(path.join(installDir, '.env'), envLine + '\n')
    const fetchStub = vi.fn().mockResolvedValue({ ok: true, status: 200 })
    const realFetch = globalThis.fetch
    globalThis.fetch = fetchStub as any
    try {
      await healthCommand()
    } finally {
      globalThis.fetch = realFetch
      fs.rmSync(installDir, { recursive: true, force: true })
    }
    const ping = execCalls.find((c) => c.args[0] === 'redis-cli')
    expect(ping, 'the command never pinged Redis through dockerExecArgs').toBeTruthy()
    return ping!.args
  }

  it('passes the .env connection string to redis-cli', async () => {
    const args = await runWith(`LEARNHOUSE_REDIS_CONNECTION_STRING=${CONN}`)
    expect(args).toEqual(['redis-cli', '-u', CONN, 'ping'])
  })

  it('pings the container it was told about, not the host', async () => {
    await runWith(`LEARNHOUSE_REDIS_CONNECTION_STRING=${CONN}`)
    expect(execCalls.find((c) => c.args[0] === 'redis-cli')!.container).toBe('learnhouse-redis-dep1')
  })

  it('with no setting in .env it still pings, and without -u', async () => {
    const args = await runWith('SOMETHING_ELSE=1')
    expect(args).toEqual(['redis-cli', 'ping'])
  })
})

describe('a password given as a query parameter is redacted too', () => {
  // Measured by a reviewer on redis-py 8.0.0: `?password=` parses, for the
  // tcp and the unix-socket form both. No `@`, so neither pass above sees it.
  it('the tcp form', () => {
    const out = redactUrlPassword('cannot parse redis://redis:6379/0?password=s3cr3t')
    expect(out).not.toContain('s3cr3t')
    expect(out).toContain('***')
  })

  it('the unix-socket form', () => {
    const out = redactUrlPassword('cannot parse unix:///var/run/redis.sock?password=s3cr3t')
    expect(out).not.toContain('s3cr3t')
  })
})
