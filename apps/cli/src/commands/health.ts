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
 * The password a Redis URL carries, or undefined when it carries none.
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
  const at = connString.lastIndexOf('@')
  const colon = connString.indexOf(':', connString.indexOf('//') + 2)
  if (at !== -1 && colon !== -1 && colon < at) {
    const user = connString.slice(connString.indexOf('//') + 2, colon)
    const secret = connString.slice(colon + 1, at)
    // An empty username is NOT `default`: redis-py leaves `username` None for
    // `redis://:pw@host` and sends a plain `AUTH pw`, so we must too.
    if (secret) return { username: user || undefined, password: secret }
  }
  // The query form. Measured on redis-py 8.0.0: `?username=` and `?password=`
  // are read, `?auth=` is not, and neither name is read in upper case. The
  // userinfo password above wins over `?password=`, which is why this comes
  // second.
  const q = (name: string) => {
    const m = connString!.match(new RegExp(`[?&]${name}=([^&\\s]+)`))
    return m ? m[1] : undefined
  }
  const password = q('password')
  return password ? { username: q('username'), password } : {}
}

/** The password only, for the redaction pass that anchors on `:secret@`. */
export function connStringPassword(connString?: string): string | undefined {
  return connStringCredentials(connString).password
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
  const secret = connStringPassword(connString)
  if (secret) {
    // The password we actually hold, taken out between the `:` and `@` that
    // delimit it in a URL. It is anchored on those two characters, which is
    // why it can see a password holding a `/`, a space or an `@` where the
    // URL-shape regex below cannot. Anchoring is also the limit: the same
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
  if (!password) return ['redis-cli', '-u', connString, 'ping']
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
  // The userinfo has to go: a URL that carries it beats `-a` on the same
  // command line, measured.
  //
  // Not covered: a `unix://` string. redis-cli 7.2.3 answers
  // `Invalid URI scheme` to `-u unix://...` whatever the credentials are, and
  // it would need `-s <path>` instead. A unix socket cannot reach a Redis in
  // another container, so no install `setup` writes can use one.
  const stripped = connString.replace(/(\/\/)[^/@]*@/, '$1')
  const argv = ['redis-cli', '--no-auth-warning', '-u', stripped]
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
