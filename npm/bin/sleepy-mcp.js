#!/usr/bin/env node
// sleepy-mcp from npm. https://github.com/jhammond045/sleepy-mcp
//
// This file is a launcher, not sleepy-mcp itself. sleepy-mcp is a native executable, and this
// package gets the one for this computer from an optional dependency (@jhammond045/sleepy-mcp-<os>-<cpu>).
// On every run it:
//   1. makes sure ~/.local/bin/sleepy-mcp (SLEEPY_MCP_INSTALL_DIR), the file install.sh installs,
//      is this release's executable (a newer sleepy-mcp, or this version built elsewhere, is kept).
//      When it is missing or older, the packaged executable is checked against the SHA-256 in
//      ../lib/release.json, which was written from the GitHub release's SHA256SUMS when this
//      package was built, and copied there in one atomic rename. Any mismatch stops here and runs
//      nothing. No sudo; nothing else is written;
//   2. runs that copy with this command's arguments, environment, working directory and stdio.
//      Where Node can (22.15+ or 23.11+, not Windows) it replaces this Node process, so no Node
//      process stays behind; otherwise it waits for it, forwards signals and exits the same way.
// The copy is what `sleepy-mcp setup` and `wrap` write into MCP client configs: a stable path that
// outlives npx's cache and npm upgrades, and runs without Node. MCP clients never start this file.
//
// There are no install scripts: everything happens here, so installs with --ignore-scripts work.
// Messages go to stderr only (stdout belongs to sleepy-mcp), and with raw writes: a Node stream on
// a pipe would make the descriptor, which sleepy-mcp shares, non-blocking.
'use strict';

const childProcess = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');

const WINDOWS = process.platform === 'win32';
const EXE = WINDOWS ? 'sleepy-mcp.exe' : 'sleepy-mcp';
const INSTALLER = 'https://jhammond045.github.io/sleepy-mcp/install.sh';

function say(text) {
  try {
    fs.writeSync(2, 'sleepy-mcp npm: ' + text + '\n');
  } catch (e) {
    // No usable stderr: nothing to tell.
  }
}

function fail(text) {
  say(text);
  process.exit(1);
}

function sha256(data) {
  return crypto.createHash('sha256').update(data).digest('hex');
}

function noop() {}

// "X.Y.Z" with an optional prerelease (build metadata ignored), or null.
function parseVersion(text) {
  const m = /^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/.exec(text);
  return m ? { core: [+m[1], +m[2], +m[3]], pre: m[4] ? m[4].split('.') : [] } : null;
}

// Semantic version precedence: negative, zero or positive.
function compareVersions(a, b) {
  for (let i = 0; i < 3; i++) {
    if (a.core[i] !== b.core[i]) return a.core[i] - b.core[i];
  }
  if (!a.pre.length || !b.pre.length) return b.pre.length - a.pre.length;
  for (let i = 0; i < Math.min(a.pre.length, b.pre.length); i++) {
    const x = a.pre[i];
    const y = b.pre[i];
    const nx = /^\d+$/.test(x);
    const ny = /^\d+$/.test(y);
    if (nx && ny && +x !== +y) return +x - +y;
    if (nx !== ny) return nx ? -1 : 1;
    if (!nx && x !== y) return x < y ? -1 : 1;
  }
  return a.pre.length - b.pre.length;
}

function loadRelease() {
  try {
    return require('../lib/release.json');
  } catch (e) {
    return fail('lib/release.json is missing: this is the unbuilt template in the repository. Build the package with `node npm/build.js`.');
  }
}

// The directory install.sh uses: SLEEPY_MCP_INSTALL_DIR, else ~/.local/bin.
function installDir() {
  const dir = process.env.SLEEPY_MCP_INSTALL_DIR;
  if (dir) {
    if (!path.isAbsolute(dir)) fail('SLEEPY_MCP_INSTALL_DIR must be an absolute path: ' + dir);
    return dir;
  }
  let home = '';
  try {
    home = os.homedir();
  } catch (e) {
    // Handled below.
  }
  if (!home || !path.isAbsolute(home)) {
    fail('cannot find your home directory; set SLEEPY_MCP_INSTALL_DIR to an absolute directory.');
  }
  return path.join(home, '.local', 'bin');
}

// What `FILE --version` says it is ("X.Y.Z"), or null when it does not run as sleepy-mcp.
function versionOf(file) {
  let r;
  try {
    r = childProcess.spawnSync(file, ['--version'], {
      stdio: ['ignore', 'pipe', 'ignore'],
      timeout: 10000,
      windowsHide: true,
    });
  } catch (e) {
    return null;
  }
  if (r.error || r.status !== 0) return null;
  const m = /^sleepy-mcp (\S+)\r?\n?$/.exec(String(r.stdout));
  return m && parseVersion(m[1]) ? m[1] : null;
}

// The packaged executable's bytes, checked against release.json. Stops on any problem.
function packaged(release, entry) {
  let manifest;
  try {
    manifest = require.resolve(entry.package + '/package.json');
  } catch (e) {
    return fail(
      'the executable for this computer is missing: ' + entry.package + '@' + release.version +
      ' was not installed. npm leaves optional dependencies out with --omit=optional (or ' +
      '--no-optional, or optional=false in an .npmrc), and a lockfile made on another OS can ' +
      'leave it out too. Reinstall with them (npm install -g sleepy-mcp --include=optional), ' +
      'or install sleepy-mcp with ' + INSTALLER + '.');
  }
  let version = null;
  try {
    version = JSON.parse(fs.readFileSync(manifest, 'utf8')).version;
  } catch (e) {
    // Reported below.
  }
  if (version !== release.version) {
    fail('found ' + entry.package + '@' + version + ' but this is sleepy-mcp ' + release.version +
         '; they must be the same version. Reinstall sleepy-mcp.');
  }
  const file = path.join(path.dirname(manifest), entry.file);
  let data;
  try {
    data = fs.readFileSync(file);
  } catch (e) {
    fail('cannot read ' + file + ': ' + e.message + '. Reinstall sleepy-mcp.');
  }
  const got = sha256(data);
  if (got !== entry.sha256) {
    fail('checksum mismatch for ' + entry.package + '@' + version + ' ' + entry.file +
         ' (expected ' + entry.sha256 + ', got ' + got + '). Nothing was installed or run. ' +
         'Reinstall sleepy-mcp; if it happens again, please report it.');
  }
  return data;
}

// Rename tmp over dest. Windows cannot replace a running executable, but it can rename it away.
function replace(tmp, dest) {
  try {
    fs.renameSync(tmp, dest);
    return;
  } catch (e) {
    if (!WINDOWS || ['EPERM', 'EACCES', 'EBUSY'].indexOf(e.code) < 0) throw e;
  }
  const old = dest + '.old-' + crypto.randomBytes(6).toString('hex');
  fs.renameSync(dest, old);
  try {
    fs.renameSync(tmp, dest);
  } catch (e) {
    try {
      fs.renameSync(old, dest);
    } catch (e2) {
      // Leave both; the error below names dest.
    }
    throw e;
  }
  try {
    fs.unlinkSync(old);
  } catch (e) {
    // Still running: removed by a later install.
  }
}

// Write the verified bytes to dest through a temporary file in the same directory: dest is either
// the old file or the complete new one, never a partial one, and a running copy keeps running.
function install(data, expected, dir, dest) {
  const tmp = path.join(dir, '.sleepy-mcp-new.' + process.pid + '.' + crypto.randomBytes(6).toString('hex'));
  let created = false;
  try {
    fs.mkdirSync(dir, { recursive: true });
    if (WINDOWS) {
      for (const name of fs.readdirSync(dir)) {
        if (name.indexOf(EXE + '.old-') === 0) {
          try {
            fs.unlinkSync(path.join(dir, name));
          } catch (e) {
            // Still running.
          }
        }
      }
    }
    const fd = fs.openSync(tmp, 'wx', 0o755);
    created = true;
    try {
      fs.writeFileSync(fd, data);
      fs.fsyncSync(fd);
    } finally {
      fs.closeSync(fd);
    }
    fs.chmodSync(tmp, 0o755);
    if (sha256(fs.readFileSync(tmp)) !== expected) throw new Error('the written copy does not match');
    replace(tmp, dest);
  } catch (e) {
    if (created) {
      try {
        fs.unlinkSync(tmp);
      } catch (e2) {
        // Already renamed or gone.
      }
    }
    fail('cannot install ' + dest + ': ' + e.message +
         '. Set SLEEPY_MCP_INSTALL_DIR to an absolute directory you can write to.');
  }
}

// Make dest this release's executable, unless it already is, or is a newer sleepy-mcp, or the same
// version built some other way (a source build, say), which are left as they are.
function ensure(release, entry, dir, dest) {
  let st = null;
  try {
    st = fs.lstatSync(dest);
  } catch (e) {
    if (e.code !== 'ENOENT') fail('cannot read ' + dest + ': ' + e.message);
  }
  if (st && st.isFile()) {
    let same = false;
    try {
      same = sha256(fs.readFileSync(dest)) === entry.sha256;
    } catch (e) {
      // Unreadable: judged by what it says it is, below.
    }
    if (same) return;
  }
  let have = null;
  if (st) {
    if (st.isDirectory()) fail(dest + ' is a directory; not touching it.');
    have = versionOf(dest);
    if (!have) {
      fail(dest + ' exists but does not run as sleepy-mcp, so it was not replaced. Move it away, ' +
           'or set SLEEPY_MCP_INSTALL_DIR to another absolute directory.');
    }
    const order = compareVersions(parseVersion(have), parseVersion(release.version));
    if (order > 0) {
      say(dest + ' is sleepy-mcp ' + have + ', newer than this package (' + release.version +
          '); running it instead. To run ' + release.version + ', set SLEEPY_MCP_INSTALL_DIR to another directory.');
      return;
    }
    if (order === 0) return;
    if (!st.isFile()) {
      fail(dest + ' links to sleepy-mcp ' + have + ', older than this package (' + release.version +
           '); not replacing a link. Remove it or update what it points to.');
    }
  }
  install(packaged(release, entry), entry.sha256, dir, dest);
  say(have ? 'updated ' + dest + ' from ' + have + ' to ' + release.version
           : 'installed sleepy-mcp ' + release.version + ' to ' + dest);
}

// Run file as a child: wait for it, forward signals, and exit the way it exited.
function runChild(file, args) {
  const forwarded = WINDOWS ? ['SIGINT', 'SIGBREAK', 'SIGHUP'] : ['SIGINT', 'SIGTERM', 'SIGHUP', 'SIGQUIT', 'SIGUSR2'];
  const child = childProcess.spawn(file, args, { stdio: 'inherit' });
  // A Ctrl+C reaches the child from the terminal as well, so it gets SIGINT twice; sleepy-mcp
  // treats a second stop signal like the first. Windows delivers Ctrl+C and Ctrl+Break to the
  // child too, and kill() there only terminates, so only SIGHUP is passed on there.
  const forward = (signal) => {
    if (WINDOWS && signal !== 'SIGHUP') return;
    try {
      child.kill(signal);
    } catch (e) {
      // Already gone.
    }
  };
  for (const signal of forwarded) process.on(signal, forward);
  child.on('error', (e) => fail('cannot run ' + file + ': ' + e.message));
  child.on('exit', (code, signal) => {
    for (const s of forwarded) process.removeListener(s, forward);
    if (signal) {
      try {
        process.kill(process.pid, signal);
      } catch (e) {
        // Not a signal this platform can raise.
      }
      process.exit(128 + (os.constants.signals[signal] || 0));
    }
    process.exit(code === null ? 1 : code);
  });
}

function run(file, args) {
  // Node warns about process.execve (experimental), and printing that warning would open a stderr
  // stream: no warnings from here on.
  process.emitWarning = noop;
  if (typeof process.execve === 'function' && !WINDOWS && !process.env.SLEEPY_MCP_NPM_NO_EXEC) {
    // Node ignores SIGPIPE and SIGXFSZ, and an ignored signal stays ignored across execve; a
    // handled one is reset to the default, which is what sleepy-mcp gets when a shell starts it.
    process.on('SIGPIPE', noop);
    process.on('SIGXFSZ', noop);
    try {
      process.execve(file, [file].concat(args), process.env);
    } catch (e) {
      // Not replaced: run it as a child instead, which reports the error if it cannot run at all.
    }
    process.removeListener('SIGPIPE', noop);
    process.removeListener('SIGXFSZ', noop);
  }
  runChild(file, args);
}

function main() {
  const release = loadRelease();
  const entry = release.platforms[process.platform + '-' + process.arch];
  if (!entry) {
    fail('no prebuilt binary for ' + process.platform + ' ' + process.arch + ' (this package has ' +
         Object.keys(release.platforms).join(', ') + '). Build it from source with ' +
         '`cargo install --locked sleepy-mcp`, or use the single-file Python launcher ' +
         '(python/sleepy_mcp.py in the repository).');
  }
  const dir = installDir();
  const dest = path.join(dir, EXE);
  ensure(release, entry, dir, dest);
  run(dest, process.argv.slice(2));
}

main();
