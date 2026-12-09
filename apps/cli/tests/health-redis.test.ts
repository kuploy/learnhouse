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

const { redisPingArgv, redisTlsArgs, explainRedisPing, redactUrlPassword, connStringCredentials, healthCommand } = await import('../src/commands/health.js')

const CONN = 'redis://default:s3cr3t@redis:6379/0'

describe('redisPingArgv — the route the ping takes (#89)', () => {
  // Every expectation here was measured against `redis:7.2.3-alpine` with
  // `--requirepass`, the image REDIS_IMAGE ships. redis-cli's URL parser is
  // narrower than redis-py's, so passing the string through untouched told
  // operators their password was refused while the API was connected.
  it('sends the credentials as flags and cuts the userinfo out of the URL', () => {
    expect(redisPingArgv(CONN)).toEqual([
      'redis-cli', '--no-auth-warning', '-u', 'redis://redis:6379/0',
      '--user', 'default', '-a', 's3cr3t', 'ping',
    ])
  })

  it('an empty username sends no --user, because redis-py sends none', () => {
    // `redis://:pw@host` is the form almost everyone writes. redis-cli reads
    // the empty username as a real username and answers
    // `NOAUTH Authentication required.` with WRONGPASS on stderr; redis-py
    // leaves `username` None and sends a plain `AUTH pw`. Measured both.
    expect(redisPingArgv('redis://:s3cr3t@redis:6379/0')).toEqual([
      'redis-cli', '--no-auth-warning', '-u', 'redis://redis:6379/0',
      '-a', 's3cr3t', 'ping',
    ])
  })

  it('a password in the query string is sent as a flag, and the query is cut', () => {
    // redis-py reads `?password=`; redis-cli ignores it. Measured: before
    // this, the line said no password was tested while the API was using one.
    //
    // The query has to GO, not just the userinfo. redis-cli's own parser takes
    // the LAST `@` in the whole string and reads the tail as the host, so a
    // password holding an `@` left in the query renamed the server. Measured on
    // redis-cli 7.2.3 against a `--requirepass 'p@ss'` server:
    // `-u redis://localhost:6379/0?password=p@ss -a p@ss` answers
    // `Could not connect to Redis at ss:6379: Name does not resolve`, on an
    // install that is fine. Cut, the same call answers PONG.
    expect(redisPingArgv('redis://redis:6379/0?password=p@ss')).toEqual([
      'redis-cli', '--no-auth-warning', '-u', 'redis://redis:6379/0',
      '-a', 'p@ss', 'ping',
    ])
  })

  it('the db number survives the cut, because redis-cli reads it from the path', () => {
    // Nothing is lost by cutting the query: redis-cli reads no query parameter
    // at all, and `-u redis://localhost:6379/3` still reports `db=3`. Measured.
    expect(redisPingArgv('redis://redis:6379/3?password=s3cr3t')).toEqual([
      'redis-cli', '--no-auth-warning', '-u', 'redis://redis:6379/3',
      '-a', 's3cr3t', 'ping',
    ])
  })

  it('the userinfo goes whole, even when the password itself holds an `@`', () => {
    // redis-py reads this as host `redis`, user None, password `p@ss` -- the
    // LAST `@` is the delimiter, and `new URL` agrees. So the host we hand
    // redis-cli is what is after that `@`, not after the first one.
    expect(redisPingArgv('redis://:p@ss@redis:6379/0')).toEqual([
      'redis-cli', '--no-auth-warning', '-u', 'redis://redis:6379/0',
      '-a', 'p@ss', 'ping',
    ])
  })

  it('a string with no password still gets its query cut', () => {
    // The no-password branch has the same parser to answer to. An `@` anywhere
    // in the query renames the host for redis-cli even when we send no
    // credentials: `?note=a@b` answers `Could not connect to Redis at b:6379`.
    // Measured. redis-py gives this string no password at all, so the flags
    // stay off and nothing here claims a password was tested.
    expect(redisPingArgv('redis://redis:6379/0?note=a@b')).toEqual([
      'redis-cli', '-u', 'redis://redis:6379/0', 'ping',
    ])
  })

  it('the host is read from the authority, not from the last `@` in the whole string', () => {
    // An `@` in the PATH must not be mistaken for the userinfo delimiter. The
    // authority ends at the first `/`, so the host here is `h:6379` and the
    // path `/db@1` rides along untouched. redis-py reads this string as host
    // `h`, password `pw`, `db=None`; redis-cli gets a host it can resolve.
    expect(redisPingArgv('redis://:pw@h:6379/db@1')).toEqual([
      'redis-cli', '--no-auth-warning', '-u', 'redis://h:6379/db@1',
      '-a', 'pw', 'ping',
    ])
  })

  it('a `rediss://` string sends the host as SNI (#101)', () => {
    // Measured from inside `redis:7.2.3-alpine` against `www.google.com:443`,
    // a certificate a normal client accepts: `-u rediss://www.google.com:443`
    // answers `SSL_connect failed: certificate verify failed`, and the same
    // call with `--sni www.google.com` completes the handshake. redis-py sends
    // SNI on every TLS connection, so without this the API was connected while
    // `health` called the certificate bad.
    expect(redisPingArgv('rediss://cache.example.com:6380/0')).toEqual([
      'redis-cli', '-u', 'rediss://cache.example.com:6380/0',
      '--sni', 'cache.example.com', 'ping',
    ])
  })

  it('a `rediss://` string with credentials sends SNI too', () => {
    // The flag has to be on BOTH branches: a managed TLS Redis is the likeliest
    // one to want a password, and the credentials branch is the one it takes.
    expect(redisPingArgv('rediss://default:s3cr3t@cache.example.com:6380/0')).toEqual([
      'redis-cli', '--no-auth-warning', '-u', 'rediss://cache.example.com:6380/0',
      '--sni', 'cache.example.com', '--user', 'default', '-a', 's3cr3t', 'ping',
    ])
  })

  it('a plain `redis://` string gets no TLS flags at all', () => {
    // What `setup` writes. `--sni` on a non-TLS connection would say TLS was
    // tried when it was not.
    expect(redisTlsArgs('redis://redis:6379/learnhouse')).toEqual([])
    expect(redisPingArgv('redis://redis:6379/learnhouse')).not.toContain('--sni')
  })

  it('the SNI host is the real host, not a password that holds an `@`', () => {
    // `redisTlsArgs` parses `cliUrl`'s output, so the userinfo is already gone.
    // Reading the raw string instead would hand redis-cli an SNI of `ss`.
    expect(redisTlsArgs('rediss://:p@ss@cache.example.com:6380/0')).toEqual([
      '--sni', 'cache.example.com',
    ])
  })

  it('`REDISS://` counts, because the scheme is case-insensitive', () => {
    expect(redisTlsArgs('REDISS://cache.example.com:6380')).toEqual([
      '--sni', 'cache.example.com',
    ])
  })

  it('a string with no password and no query goes through untouched', () => {
    // What `setup` writes. No flags, so nothing claims a password was sent.
    expect(redisPingArgv('redis://redis:6379/learnhouse')).toEqual([
      'redis-cli', '-u', 'redis://redis:6379/learnhouse', 'ping',
    ])
  })

  it('a unix socket path is left alone', () => {
    // `unix:///var/run/redis.sock` has an EMPTY authority and the whole path
    // after it. Cutting at the first `/` of the authority would be right here
    // by luck, but the rule is the same one: no `@`, so nothing is removed.
    expect(redisPingArgv('unix:///var/run/redis.sock')).toEqual([
      'redis-cli', '-u', 'unix:///var/run/redis.sock', 'ping',
    ])
  })

  it('still pings when there is no connection string to use', () => {
    // A Redis answering nothing at all is worth saying even then. The line it
    // prints is the one pinned below, which claims nothing about credentials.
    expect(redisPingArgv(undefined)).toEqual(['redis-cli', 'ping'])
  })
})

describe('connStringCredentials — the two parsers have to agree', () => {
  // Measured on redis-py 8.0.0, in the API's own venv.
  it('an empty username is not `default`', () => {
    expect(connStringCredentials('redis://:s3cr3t@redis:6379/0'))
      .toEqual({ password: 's3cr3t' })
  })

  it('a username is kept', () => {
    expect(connStringCredentials('redis://alice:s3cr3t@redis:6379/0'))
      .toEqual({ username: 'alice', password: 's3cr3t' })
  })

  it('the query form, both names', () => {
    expect(connStringCredentials('redis://redis:6379/0?username=alice&password=s3cr3t'))
      .toEqual({ username: 'alice', password: 's3cr3t' })
  })

  it('the userinfo password wins over the query one, as redis-py does', () => {
    expect(connStringCredentials('redis://:first@redis:6379/0?password=second'))
      .toEqual({ password: 'first' })
  })

  it('`?auth=` is not a password redis-py reads, so none is claimed', () => {
    expect(connStringCredentials('redis://redis:6379/0?auth=s3cr3t')).toEqual({})
  })

  it('nor is the name in upper case', () => {
    expect(connStringCredentials('redis://redis:6379/0?PASSWORD=s3cr3t')).toEqual({})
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

describe('the password we send — the one question every claim rests on', () => {
  const pw = (s?: string) => connStringCredentials(s).password

  it('reads a password out of a URL that has one', () => {
    expect(pw(CONN)).toBe('s3cr3t')
  })

  it('a password holding a slash comes back whole, written the way it must be', () => {
    // `%2F` is how an operator writes a `/`. A raw one is not a working
    // string at all: redis-py 8.0.0 refuses
    // `redis://default:pa/ss@h:6379/0` with "Port could not be cast to
    // integer value as 'pa'". That message does not echo the URL either, so a
    // raw slash reaches nothing live -- it is only held by the redaction row
    // above, which is what keeps the bound at `?` rather than the first `/`.
    expect(pw('redis://default:pa%2Fss@redis:6379/0')).toBe('pa/ss')
  })

  it('what setup writes has none', () => {
    expect(pw('redis://redis:6379/learnhouse')).toBeUndefined()
    expect(pw('redis://redis:6379/0')).toBeUndefined()
  })

  it('no string at all has none', () => {
    expect(pw(undefined)).toBeUndefined()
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
    expect(args).toEqual([
      'redis-cli', '--no-auth-warning', '-u', 'redis://redis:6379/0',
      '--user', 'default', '-a', 's3cr3t', 'ping',
    ])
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

describe('an upper-case query parameter is redacted too', () => {
  // redis-py does not read it, so it is not the live password — see
  // connStringCredentials above, which is case-sensitive on purpose. It is
  // still a secret in the operator's setting, and redaction is generous.
  it('both sides agree on this', () => {
    const out = redactUrlPassword('cannot parse redis://redis:6379/0?PASSWORD=s3cr3t')
    expect(out).not.toContain('s3cr3t')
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

describe('a query-parameter password holding a space', () => {
  // Measured on redis-py 8.0.0: `?password=my pass` parses to `'my pass'`, so
  // this is a real password, not a malformed string. The generic last pass
  // stops at the space and would leave `*** pass`.
  it('loses its tail too', () => {
    const conn = 'redis://redis:6379/0?password=my pass'
    const out = redactUrlPassword(`cannot parse ${conn}`, conn)
    // The whole string, because the tail is the leak. Without the verbatim
    // pass this reads `password=*** pass`, which satisfies both
    // `not.toContain('my pass')` and `toContain('password=***')`.
    expect(out).toBe('cannot parse redis://redis:6379/0?password=***')
  })

  it('a `+` is a space to redis-py, and the raw text is what we redact', () => {
    const conn = 'redis://redis:6379/0?password=a+b c'
    const out = redactUrlPassword(`cannot parse ${conn}`, conn)
    expect(out).toBe('cannot parse redis://redis:6379/0?password=***')
  })

  it('a one-character password leaves the operator their diagnostic', () => {
    // The pass is anchored on `password=`, not replaced wherever it appears.
    // Unanchored, this would read `Error 61 conn***cting to r***dis:6379`.
    const out = redactUrlPassword(
      'Error 61 connecting to redis:6379',
      'redis://redis:6379/0?password=e',
    )
    expect(out).toBe('Error 61 connecting to redis:6379')
  })
})

describe('URL-decoding, which lifting the password out of -u made ours', () => {
  // redis-cli decoded the URL it was handed. Sending the credentials as flags
  // took that job off it, so every one of these is what redis-py 8.0.0 reads
  // from the same string, measured against its own parser.
  const pw = (s: string) => connStringCredentials(s).password

  it('a space written as a space', () => {
    expect(pw('redis://h:6399/0?password=my pass')).toBe('my pass')
  })

  it('a space written as %20', () => {
    expect(pw('redis://h:6399/0?password=a%20b')).toBe('a b')
  })

  it('a space written as + — a `+` is a space in a query string', () => {
    expect(pw('redis://h:6399/0?password=a+b')).toBe('a b')
  })

  it('a slash in the userinfo, written %2F as it must be', () => {
    expect(pw('redis://:a%2Fb@h/0')).toBe('a/b')
  })

  it('an @ in the userinfo, written %40', () => {
    expect(pw('redis://:p%40ss@h/0')).toBe('p@ss')
  })

  it('an @ in a query-string password, which needs no escaping', () => {
    expect(pw('redis://h:6399/0?password=p@ss')).toBe('p@ss')
  })

  it('an @ in some other parameter is not a password', () => {
    // The `@` finding from review 6162067837: a bare `@` anywhere in the
    // string used to read as userinfo and invent a password.
    expect(connStringCredentials('redis://h:6399/0?note=a@b')).toEqual({})
  })

  it('the flags carry the decoded password, not the raw slice', () => {
    expect(redisPingArgv('redis://h:6399/0?password=my pass')).toEqual([
      'redis-cli', '--no-auth-warning', '-u', 'redis://h:6399/0',
      '-a', 'my pass', 'ping',
    ])
  })

  it('the username is decoded too, and reaches --user decoded', () => {
    // Measured on redis-py 8.0.0: `redis://bo%20b:pw@h/0` authenticates as
    // `bo b`, and `?username=bo%20b` the same. Sending `bo%20b` as the
    // username is a different user as far as Redis ACLs are concerned.
    expect(connStringCredentials('redis://bo%20b:pw@h/0')).toEqual({
      username: 'bo b',
      password: 'pw',
    })
    expect(redisPingArgv('redis://bo%20b:pw@h/0')).toEqual([
      'redis-cli', '--no-auth-warning', '-u', 'redis://h/0',
      '--user', 'bo b', '-a', 'pw', 'ping',
    ])
  })

  it('and the userinfo still goes, decoded, with the URL cut', () => {
    expect(redisPingArgv('redis://:a%2Fb@h/0')).toEqual([
      'redis-cli', '--no-auth-warning', '-u', 'redis://h/0', '-a', 'a/b', 'ping',
    ])
  })
})
