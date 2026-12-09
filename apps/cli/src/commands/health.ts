import * as p from '@clack/prompts'
import pc from 'picocolors'
import { findInstallDir, readConfig } from '../services/config-store.js'
import { readEnvVar } from './update-ee.js'
import {
  autoDetectDeploymentId,
  dockerExec,
  dockerExecArgs,
  dockerStats,
  dockerStatsForContainers,
  getDockerDiskUsage,
  isContainerRunning,
  listDeploymentContainers,
} from '../services/docker.js'

function pass(msg: string): string { return `${pc.green('●')} ${msg}` }
function fail(msg: string): string { return `${pc.red('●')} ${msg}` }

/**
 * The username and password a Redis URL carries, read the way redis-py reads
 * them, because the point of this check is to reach Redis the way the API does.
 *
 * Both come back decoded. redis-cli used to do that decoding, when the whole
 * URL went to `-u`; sending the credentials as flags made it ours.
 *
 * `setup` writes `redis://redis:6379/learnhouse` for a local Redis
 * (templates/env.ts) and `redis://redis:6379/0` for EE (templates/ee.ts), and
 * the container it writes runs `redis-server --appendonly yes` with no
 * `requirepass` (templates/docker-compose.ts). So a connection string being
 * present says nothing about a password being in it, and every line that
 * claims credentials were tested has to ask this instead.
 */
export function connStringCredentials(
  connString?: string,
): { username?: string; password?: string } {
  if (!connString) return {}
  let url: URL
  try {
    url = new URL(connString)
  } catch {
    return {}
  }
  // Lifting the password out of `-u` moved URL-decoding from redis-cli to us,
  // so we have to do it. `URL.password` is still percent-encoded; redis-py
  // decodes. Measured on redis-py 8.0.0: `redis://:a%2Fb@h/0` authenticates
  // with `a/b`, and `%2F` is what an operator must write for a `/`.
  if (url.password) {
    // An empty username is NOT `default`: redis-py leaves `username` None for
    // `redis://:pw@host` and sends a plain `AUTH pw`, so we must too.
    return {
      username: url.username ? decodeOrRaw(url.username) : undefined,
      password: decodeOrRaw(url.password),
    }
  }
  // The query form, which the userinfo above wins over — the same precedence
  // redis-py has. `searchParams` decodes, and a `+` is a space there as it is
  // to redis-py: `?password=a+b` and `?password=a%20b` both give `a b`.
  //
  // Case-sensitive, and `auth=` is not looked up, because redis-py reads
  // neither. Measured on redis-py 8.0.0: `?PASSWORD=x` and `?auth=x` both
  // leave `password` None. Sending a password redis-py would not send would
  // make this check lie in the other direction.
  const password = url.searchParams.get('password')
  if (!password) return {}
  return { username: url.searchParams.get('username') ?? undefined, password }
}

/** `decodeURIComponent` that gives the raw text back on a malformed escape. */
function decodeOrRaw(s: string): string {
  try {
    return decodeURIComponent(s)
  } catch {
    return s
  }
}

/**
 * The URL we hand `redis-cli -u`: the host, the port and the db path, with the
 * userinfo and the whole query cut off. See `redisPingArgv` for the measurements.
 *
 * The authority ends at the first `/`, `?` or `#`, which is ordinary URL
 * parsing -- and deliberately NOT the bound `rawUserinfoPassword` uses. That one
 * stops at `?` so a raw `/` in a password stays inside the slice it redacts.
 * Here we want the real host, and a raw `/` in a password is not a usable string
 * anyway: redis-py 8.0.0 refuses it.
 *
 * An `@` in the PATH therefore stays in the path, where it belongs, and that is
 * the half worth knowing: redis-cli reads the last `@` in the WHOLE string and
 * takes the tail as the host. Measured by `review-a-35` on redis-cli (review
 * 6163297547): `-u redis://host:6399/db@1` dials a host called `1`. Cutting the
 * authority at the first `/` is what keeps that out of the host, and it is why
 * this function hands `-u` a path it has not touched. `rawUserinfoPassword`'s
 * docblock says what REDACTION does with the same string, which is the cosmetic
 * half of it.
 */
function cliUrl(connString: string): string {
  const start = connString.indexOf('//')
  if (start === -1) return connString
  const head = connString.slice(0, start + 2)
  const rest = connString.slice(start + 2)
  const query = rest.search(/[?#]/)
  const beforeQuery = query === -1 ? rest : rest.slice(0, query)
  const slash = beforeQuery.indexOf('/')
  const authority = slash === -1 ? beforeQuery : beforeQuery.slice(0, slash)
  const path = slash === -1 ? '' : beforeQuery.slice(slash)
  const at = authority.lastIndexOf('@')
  return head + (at === -1 ? authority : authority.slice(at + 1)) + path
}

/**
 * The userinfo password exactly as it appears in the string — the raw text a
 * message echoing the URL will contain, which is what redaction has to match.
 *
 * Bounded to everything before the query. `@` is legal in a query-string
 * password, so searching the whole string for the last `@` spliced the host and
 * the query into one "password": measured, `redis://h:6399/0?password=p@ss`
 * made the message read `redis://h:***@ss`.
 *
 * The bound is `?` and not the first `/`, which leaves a raw `/` in the password
 * inside the slice. No live string needs that: redis-py 8.0.0 refuses
 * `redis://default:pa/ss@h:6379/0` outright, and its message is only "Port could
 * not be cast to integer value as 'pa'", which does not echo the URL at all --
 * measured, both of them. So do not add a pass for a raw `/`; this one already
 * covers it, and it is kept only because the text we redact is whatever a caller
 * hands us. If any message ever does carry the URL whole, the password still goes.
 *
 * One cost of that wider bound, raised in review 6162685342 and cosmetic: an `@`
 * in the PATH is now inside the slice too, so it is what gets replaced.
 * `redactUrlPassword('tried redis://:pw@h:6379/db@1 ...')` reads
 * `tried redis://:***@1 ...`. The password still goes, which is the whole job,
 * and redis-py gives that string `db=None` anyway -- so this is left as it is
 * rather than earning a pass of its own.
 */
function rawUserinfoPassword(connString: string): string | undefined {
  const start = connString.indexOf('//')
  if (start === -1) return undefined
  const rest = connString.slice(start + 2)
  const end = rest.search(/[?#]/)
  const authority = end === -1 ? rest : rest.slice(0, end)
  const at = authority.lastIndexOf('@')
  if (at === -1) return undefined
  const colon = authority.indexOf(':')
  if (colon === -1 || colon > at) return undefined
  return authority.slice(colon + 1, at) || undefined
}

/**
 * Take any password out of text that is about to be printed.
 *
 * `redis-cli` can quote the URI it was given back at you, and that URI carries
 * the Redis password. The health check prints what the server said, so it
 * cannot print it raw.
 */
export function redactUrlPassword(text: string, connString?: string): string {
  let out = text
  const secret = connString ? rawUserinfoPassword(connString) : undefined
  if (secret) {
    // The userinfo password exactly as the string spells it, taken out
    // between the `:` and `@` that delimit it. Raw, not decoded: the message
    // echoes the URL, so `%2F` is what is sitting in the text. Anchored on
    // those two characters, which is why it can see a password holding a `/`,
    // a space or an `@` where the URL-shape regex below cannot. Anchoring is
    // also the limit: the same
    // password sitting anywhere else in the message comes through whole. A
    // reviewer measured `AUTH failed for password 'pa/ss'` doing exactly
    // that. redis-py's auth errors do not echo the password, and shredding
    // the operator's diagnostic is the worse trade.
    //
    // Anchored, not replaced wherever it appears: a password of `e` would
    // otherwise turn "Error 61 connecting to redis:6379" into
    // "Error 61 conn***cting to r***dis:6379", and a password of `6379` would
    // hide the port. What the server said is the operator's diagnostic.
    out = out.split(`:${secret}@`).join(':***@')
  }
  if (connString) {
    // The query form of the password we hold, taken verbatim out of the string
    // itself, and anchored on `<name>=` for the same reason as above. This pass
    // exists because a password may hold a space: measured on redis-py 8.0.0,
    // `?password=my pass` parses to `'my pass'`, and the `[^&\s]+` class in the
    // last pass stops at the space — it would leave `*** pass`.
    for (const m of connString.matchAll(/[?&](password|auth)=([^&]+)/gi)) {
      if (m[2]) out = out.split(`${m[1]}=${m[2]}`).join(`${m[1]}=***`)
    }
  }
  out = out.replace(/(\/\/[^/\s:@]*:)[^/\s@]+(@)/g, '$1***$2')
  // A third shape: redis takes the password as a query parameter too, and
  // `redis://redis:6379/0?password=s3cr3t` has no `@` for either pass above.
  return out.replace(/([?&](?:password|auth)=)[^&\s]+/gi, '$1***')
}

/**
 * The TLS flags a `rediss://` string needs, and nothing for a `redis://` one.
 *
 * `rediss://` turns TLS on by itself: redis-cli reads the scheme, so `--tls`
 * adds nothing. Measured on redis-cli 7.2.3 (the `REDIS_IMAGE` build, which is
 * compiled with OpenSSL -- it accepts `--tls` rather than answering
 * "Unrecognized option"): `-u rediss://127.0.0.1:6380` against a TLS server
 * does a handshake, and against a plain one it hangs in it.
 *
 * What it does NOT do by itself is send SNI, and that is the false red in
 * learnhouse#101. redis-cli verifies the server certificate against the system
 * CA store, and without a server name it has no name to verify against or to
 * select a certificate with. Measured against `www.google.com:443` from inside
 * `redis:7.2.3-alpine`, a public certificate a normal client accepts:
 *
 * - `-u rediss://www.google.com:443` -> `SSL_connect failed: certificate
 *   verify failed`, and adding `--cacert /etc/ssl/certs/ca-certificates.crt`
 *   does not change it.
 * - `-u rediss://www.google.com:443 --sni www.google.com` -> the handshake
 *   succeeds (redis-cli then reports `Protocol error, got "H"`, which is the
 *   HTTP reply -- a TLS connection that was established).
 *
 * redis-py sends SNI for every TLS connection, because `ssl.create_default_context`
 * is given `server_hostname` -- measured on the same host, handshake ok. So the
 * API connects and this check said the certificate was bad: an install that is
 * fine, reported broken.
 *
 * The flag only ever helps, because redis-cli 7.2.3 does not verify the
 * hostname against the certificate -- measured against the test server with
 * `--sni not-the-host`, which still answers PONG. So sending the host from the
 * connection string cannot turn a working check red, and on a server with one
 * certificate (an IP-addressed one, say) it is simply a no-op.
 *
 * Still not covered, and it is a hang rather than a wrong message: a
 * `rediss://` string pointing at a server that speaks no TLS. redis-cli has no
 * connect-timeout option (7.2.3 has `--pipe-timeout` only, and `-t` is
 * redis-benchmark's), so it sits in the handshake until `dockerExecArgs`' 10s
 * `timeout` kills it, and a kill leaves stdout and stderr empty -- which is
 * the one path that still prints `Redis not responding`. The API would not
 * reach such a server either, so the install is not fine in that case.
 */
export function redisTlsArgs(connString: string): string[] {
  if (!/^rediss:\/\//i.test(connString)) return []
  let host: string
  try {
    // Parsed from `cliUrl`, not the raw string: the userinfo is already out,
    // so a password holding an `@` cannot end up here as the host.
    host = new URL(cliUrl(connString)).hostname
  } catch {
    return []
  }
  if (!host) return []
  return ['--sni', host]
}


/**
 * The `redis-cli` argv that reaches Redis the way the API does (#89).
 *
 * The old check ran a bare `redis-cli ping` inside the container, which
 * authenticates not at all (`git show origin/dev:apps/cli/src/commands/health.ts`,
 * step 3). What that costs is not what #89 says. Measured on
 * redis:7.2.3-alpine:
 *
 * - No `requirepass`, which is what `setup` writes: the bare ping and the API
 *   do the same thing and both get PONG. Nothing was wrong and nothing is.
 * - A `requirepass` the operator set by hand: the bare ping is answered
 *   `NOAUTH Authentication required.` whatever the API's own password is. So
 *   the old check went RED on a correctly configured instance, and red again
 *   on a wrong password, and the operator could not tell the two apart.
 *
 * Pinging with the API's own connection string separates them: the right
 * password answers PONG, the wrong one `AUTH failed: WRONGPASS`, and the line
 * says which. It does not turn a green into a red -- #89 has that backwards.
 *
 * With no connection string to use we still ping, because a Redis that is not
 * answering at all is worth saying; `explainRedisPing` is then told that no
 * credentials were tested, so the line does not claim more than it checked.
 */
export function redisPingArgv(connString: string | undefined): string[] {
  if (!connString) return ['redis-cli', 'ping']
  const { username, password } = connStringCredentials(connString)
  const tls = redisTlsArgs(connString)
  if (!password) return ['redis-cli', '-u', cliUrl(connString), ...tls, 'ping']
  // The credentials go as flags, and the URL's own userinfo is cut out.
  //
  // Measured against `redis:7.2.3-alpine` with `--requirepass`, the image
  // REDIS_IMAGE ships: `-u redis://:pw@host` answers
  // `NOAUTH Authentication required.` with `WRONGPASS` on stderr, because
  // redis-cli reads the empty username as a real username rather than
  // defaulting to `default`. `-u redis://default:pw@host` answers PONG.
  // redis-py accepts both, so the commonest string an operator writes left
  // the API connected and this check saying the password was refused.
  // `?password=` is a third form redis-py reads and redis-cli ignores.
  //
  // The userinfo has to go, but only a userinfo carrying a PASSWORD beats `-a`
  // on the same command line. Measured on redis-cli 7.2.3:
  // `-u redis://ss@h:6399/0 -a p@ss` answers PONG, so a userinfo with no colon
  // is ignored rather than read as a username, while `--user ss -a p@ss`
  // answers WRONGPASS. Stripping it is right either way -- the flags below are
  // the only credentials we want sent -- and the reason is that narrow.
  //
  // The QUERY has to go with it, and that is `cliUrl`'s other half. redis-cli's
  // own URL parser is the unbounded one: it takes the last `@` in the whole
  // string and reads the tail as the host. Measured on redis-cli 7.2.3 against
  // a `--requirepass 'p@ss'` server, with the query left in:
  // `-u redis://localhost:6379/0?password=p@ss -a p@ss` answers
  // `Could not connect to Redis at ss:6379: Name does not resolve`, and
  // `?note=a@b` answers the same about a host `b`. Both on an install that is
  // fine. Cut, the first answers PONG. Nothing is lost: redis-cli reads no
  // query parameter at all, the credentials travel as flags, and the db number
  // lives in the path -- `-u redis://localhost:6379/3` still reports `db=3`.
  //
  // Not covered: a `unix://` string. redis-cli 7.2.3 answers
  // `Invalid URI scheme` to `-u unix://...` whatever the credentials are, and
  // it would need `-s <path>` instead. A unix socket cannot reach a Redis in
  // another container, so no install `setup` writes can use one.
  const stripped = cliUrl(connString)
  const argv = ['redis-cli', '--no-auth-warning', '-u', stripped, ...tls]
  if (username) argv.push('--user', username)
  return [...argv, '-a', password, 'ping']
}

/**
 * Turn what `redis-cli` said into the line the operator reads.
 *
 * `output` is stdout only. redis-cli puts its "using a password on the
 * command line may not be safe" warning on stderr, so stdout stays a clean
 * `PONG`, and it exits 0 even when AUTH was refused -- the refusal arrives as
 * text, never as a status. Measured with redis-cli 8.2.2 against
 * redis:7.2.3-alpine, the image `REDIS_IMAGE` ships.
 *
 * Only one of the two mismatches can happen on that image. A Redis that wants
 * a password the API does not match answers `NOAUTH` or
 * `AUTH failed: WRONGPASS`, and that is the one an operator hits. The reverse
 * -- Redis wanting no password while the API sends one -- is accepted: from
 * Redis 6 the default user is `nopass` and takes any password, which I
 * measured on 7.2.3 for both redis-cli and redis-py. Its branch is kept for an
 * external Redis 5 or older, where the server does answer
 * `ERR Client sent AUTH, but no password is set`.
 */
export function explainRedisPing(
  output: string,
  connString?: string,
): { ok: boolean; message: string } {
  const text = redactUrlPassword(output.trim(), connString)
  // Not `Boolean(connString)`: on every install `setup` writes, the string is
  // present and carries no password, so that would have claimed credentials
  // were tested when none were sent.
  const authenticated = Boolean(connStringCredentials(connString).password)
  const fix =
    "compare the password in LEARNHOUSE_REDIS_CONNECTION_STRING against Redis's requirepass"
  if (text === 'PONG') {
    return authenticated
      ? { ok: true, message: "Redis responding, with the credentials the API uses" }
      : connString
        ? {
          ok: true,
          message:
              'Redis responding — no password tested, because the '
              + 'LEARNHOUSE_REDIS_CONNECTION_STRING in .env carries none. That is '
              + 'what setup writes, so this is the normal case.',
        }
        : {
          ok: true,
          message:
              'Redis responding — no credentials tested, because '
              + 'LEARNHOUSE_REDIS_CONNECTION_STRING is not in .env. The API may still '
              + 'take one from config.yaml, and this ping does not check that one.',
        }
  }
  if (/no password is set/i.test(text)) {
    return {
      ok: false,
      message: `Redis has no password set and the API sends one — ${fix}`,
    }
  }
  if (/NOAUTH|WRONGPASS|AUTH failed|invalid password|without any password/i.test(text)) {
    // A wrong password puts `NOAUTH Authentication required.` on stdout and
    // `AUTH failed: WRONGPASS ...` on stderr, so this branch is what carries
    // a refusal. Sending no password gets the same stdout, which is why the
    // message asks whether one was sent rather than assuming it was.
    return authenticated
      ? { ok: false, message: `Redis refused the credentials the API uses — ${fix}` }
      : {
        ok: false,
        message:
            'Redis wants a password and this check sent none, because the '
            + 'LEARNHOUSE_REDIS_CONNECTION_STRING in .env carries none. Put the '
            + "password Redis's requirepass is set to in that setting.",
      }
  }
  return { ok: false, message: `Redis returned: ${text || 'nothing'}` }
}

export async function healthCommand() {
  const dir = findInstallDir()
  const config = readConfig(dir)
  if (!config) {
    p.log.error('No LearnHouse installation found. Run setup first.')
    process.exit(1)
  }

  p.intro(pc.cyan('LearnHouse Health Check'))

  const id = config.deploymentId || autoDetectDeploymentId()
  if (!id) {
    p.log.error('No deployment found. Start services first.')
    process.exit(1)
  }

  // 1. Container status
  p.log.step('Container Status')
  const containers = listDeploymentContainers(id)
  if (containers.length === 0) {
    p.log.message(fail('No containers found. Are services running?'))
  } else {
    for (const c of containers) {
      const isUp = c.status.toLowerCase().startsWith('up')
      const svcName = c.name.replace(`-${id}`, '')
      p.log.message(isUp ? pass(`${svcName} — ${c.status}`) : fail(`${svcName} — ${c.status}`))
    }
  }

  // 2. Database connection
  p.log.step('Database')
  const dbContainer = `learnhouse-db-${id}`
  if (isContainerRunning(dbContainer)) {
    try {
      dockerExec(dbContainer, 'pg_isready -U learnhouse')
      p.log.message(pass('PostgreSQL accepting connections'))
    } catch {
      p.log.message(fail('PostgreSQL not ready'))
    }
  } else {
    p.log.message(fail('Database container not running'))
  }

  // 3. Redis ping, with the credentials the API uses (#89)
  p.log.step('Redis')
  const redisContainer = `learnhouse-redis-${id}`
  if (isContainerRunning(redisContainer)) {
    const connString = readEnvVar(dir, 'LEARNHOUSE_REDIS_CONNECTION_STRING')
    let verdict: { ok: boolean; message: string }
    try {
      verdict = explainRedisPing(dockerExecArgs(redisContainer, redisPingArgv(connString)), connString)
    } catch (err: any) {
      // Reached when `docker exec` itself fails, not when AUTH is refused:
      // redis-cli exits 0 and says so in its output. Older builds may differ,
      // so anything the failure did say is explained the same way rather than
      // flattened to "not responding", which would send the operator looking
      // at the wrong thing.
      const said = `${err?.stdout ?? ''}${err?.stderr ?? ''}`.trim()
      verdict = said
        ? explainRedisPing(said, connString)
        : { ok: false, message: 'Redis not responding' }
    }
    p.log.message(verdict.ok ? pass(verdict.message) : fail(verdict.message))
  } else {
    p.log.message(fail('Redis container not running'))
  }

  // 4. HTTP endpoint
  p.log.step('HTTP Endpoint')
  const protocol = config.useHttps ? 'https' : 'http'
  const portSuffix = (config.useHttps && config.httpPort === 443) || (!config.useHttps && config.httpPort === 80) ? '' : `:${config.httpPort}`
  const healthUrl = `${protocol}://${config.domain}${portSuffix}/api/v1/health`
  try {
    const start = Date.now()
    const resp = await fetch(healthUrl, { signal: AbortSignal.timeout(5000) })
    const elapsed = Date.now() - start
    if (resp.ok) {
      p.log.message(pass(`${healthUrl} — ${resp.status} (${elapsed}ms)`))
    } else {
      p.log.message(fail(`${healthUrl} — ${resp.status} (${elapsed}ms)`))
    }
  } catch (err: any) {
    p.log.message(fail(`${healthUrl} — ${err.message || 'unreachable'}`))
  }

  // 5. Disk usage
  p.log.step('Disk Usage')
  try {
    const diskOutput = getDockerDiskUsage()
    p.log.message(pc.dim(diskOutput.trim()))
  } catch {
    p.log.message(fail('Could not retrieve disk usage'))
  }

  // 6. Resource usage
  p.log.step('Resource Usage')
  try {
    const stats = dockerStats(config.installDir)
    p.log.message(pc.dim(stats.trim()))
  } catch {
    // Fallback: use docker stats directly with container names
    try {
      const names = containers.filter((c) => c.status.toLowerCase().startsWith('up')).map((c) => c.name)
      if (names.length > 0) {
        const stats = dockerStatsForContainers(names)
        p.log.message(pc.dim(stats.trim()))
      } else {
        p.log.message(fail('No running containers to get stats from'))
      }
    } catch {
      p.log.message(fail('Could not retrieve resource stats'))
    }
  }

  p.outro(pc.dim('Health check complete'))
}
