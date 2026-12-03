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
 * Take any password out of text that is about to be printed.
 *
 * `redis-cli` can quote the URI it was given back at you, and that URI carries
 * the Redis password. The health check prints what the server said, so it
 * cannot print it raw.
 */
export function redactUrlPassword(text: string, connString?: string): string {
  let out = text
  if (connString) {
    // The password we actually hold, taken out by position. This pass is the
    // only one that can see a password holding a `/`, a space or an `@`: the
    // URL-shape regex below matches none of those, so it leaves such a
    // password whole.
    const at = connString.lastIndexOf('@')
    const colon = connString.indexOf(':', connString.indexOf('//') + 2)
    if (at !== -1 && colon !== -1 && colon < at) {
      const secret = connString.slice(colon + 1, at)
      if (secret) out = out.split(secret).join('***')
    }
  }
  return out.replace(/(\/\/[^/\s:@]*:)[^/\s@]+(@)/g, '$1***$2')
}

/**
 * The `redis-cli` argv that reaches Redis the way the API does (#89).
 *
 * The old check ran a bare `redis-cli ping` inside the Redis container, which
 * authenticates not at all. The API authenticates from the connection string
 * instead. So Redis would answer the ping and refuse the API, and the
 * operator's only green light said Redis was fine.
 *
 * With no connection string to use we still ping, because a Redis that is not
 * answering at all is worth saying; `explainRedisPing` is then told that no
 * credentials were tested, so the line does not claim more than it checked.
 */
export function redisPingArgv(connString: string | undefined): string[] {
  if (!connString) return ['redis-cli', 'ping']
  return ['redis-cli', '-u', connString, 'ping']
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
  const authenticated = Boolean(connString)
  const fix =
    "compare the password in LEARNHOUSE_REDIS_CONNECTION_STRING against Redis's requirepass"
  if (text === 'PONG') {
    return authenticated
      ? { ok: true, message: "Redis responding, with the credentials the API uses" }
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
    return {
      ok: false,
      message: `Redis refused the credentials the API uses — ${fix}`,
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
