#!/usr/bin/env node
// Builds the npm packages of one sleepy-mcp release from that release's GitHub assets.
//
//   node npm/build.js --assets DIR --version X.Y.Z --out DIR [--pack]
//
// --assets holds what the GitHub release has: sleepy-mcp-<target>[.exe] for the five targets below
// and SHA256SUMS. Each executable must have exactly one valid SHA256SUMS line and match it, and its
// header must be an executable for its target (ELF, Mach-O or PE, for the right CPU). Any problem
// stops the build before anything is written.
//
// --out (missing or empty) receives one directory per package:
//   sleepy-mcp/              the `sleepy-mcp` bin (bin/sleepy-mcp.js, the launcher) and
//                            lib/release.json: each platform's package, file and SHA-256, the
//                            values the launcher checks before it installs or runs anything;
//   sleepy-mcp-<os>-<cpu>/   @jhammond045/sleepy-mcp-<os>-<cpu>: one executable, with `os` and `cpu` set so
//                            npm installs only the one for the computer;
// and packages.json, the packages in publish order (the platform packages first, then sleepy-mcp,
// which depends on them at this exact version). With --pack, `npm pack` packs each one into
// --out/tarballs, and packages.json records each tarball and its integrity.
//
// This script downloads nothing and publishes nothing: .github/workflows/npm.yml downloads the
// release and npm/publish.js publishes. No package has install scripts.
'use strict';

const childProcess = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const HERE = __dirname;
const SCOPE = '@jhammond045';
const PLATFORMS = [
  { key: 'linux-x64', os: 'linux', cpu: 'x64', target: 'x86_64-unknown-linux-musl',
    label: 'Linux x64 (static, any libc)', kind: 'elf', machine: 0x3e },
  { key: 'linux-arm64', os: 'linux', cpu: 'arm64', target: 'aarch64-unknown-linux-musl',
    label: 'Linux ARM64 (static, any libc)', kind: 'elf', machine: 0xb7 },
  { key: 'darwin-arm64', os: 'darwin', cpu: 'arm64', target: 'aarch64-apple-darwin',
    label: 'macOS on Apple silicon', kind: 'macho', machine: 0x0100000c },
  { key: 'darwin-x64', os: 'darwin', cpu: 'x64', target: 'x86_64-apple-darwin',
    label: 'macOS on Intel', kind: 'macho', machine: 0x01000007 },
  { key: 'win32-x64', os: 'win32', cpu: 'x64', target: 'x86_64-pc-windows-msvc',
    label: 'Windows x64 (experimental)', kind: 'pe', machine: 0x8664, ext: '.exe' },
];
const VERSION = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?$/;
const USAGE = 'usage: node npm/build.js --assets DIR --version X.Y.Z --out DIR [--pack]';

function die(text) {
  process.stderr.write('npm/build.js: ' + text + '\n');
  process.exit(1);
}

function parseArgs(argv) {
  const opts = { pack: false };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--pack') {
      opts.pack = true;
    } else if (a === '--assets' || a === '--version' || a === '--out') {
      if (i + 1 >= argv.length) die(a + ' needs a value\n' + USAGE);
      opts[a.slice(2)] = argv[++i];
    } else if (a === '-h' || a === '--help') {
      process.stdout.write(USAGE + '\n');
      process.exit(0);
    } else {
      die('unknown argument: ' + a + '\n' + USAGE);
    }
  }
  for (const k of ['assets', 'version', 'out']) {
    if (!opts[k]) die('--' + k + ' is required\n' + USAGE);
  }
  if (!VERSION.test(opts.version)) die('not a release version: ' + opts.version + ' (expected X.Y.Z, no "v")');
  return opts;
}

// SHA256SUMS in sha256sum's format (`HASH  NAME`, or `HASH *NAME`): name -> every hash given.
function readSums(file) {
  let text;
  try {
    text = fs.readFileSync(file, 'utf8');
  } catch (e) {
    die('cannot read ' + file + ': ' + e.message);
  }
  const sums = new Map();
  for (const line of text.split('\n')) {
    const m = /^(\S+) [ *](.+?)\r?$/.exec(line);
    if (!m) continue;
    if (!sums.has(m[2])) sums.set(m[2], []);
    sums.get(m[2]).push(m[1]);
  }
  return sums;
}

// [kind, machine] from an executable's header, or null.
function header(data) {
  if (data.length >= 20 && data.readUInt32BE(0) === 0x7f454c46 && data[4] === 2 && data[5] === 1) {
    return ['elf', data.readUInt16LE(18)];
  }
  if (data.length >= 8 && data.readUInt32LE(0) === 0xfeedfacf) return ['macho', data.readUInt32LE(4)];
  if (data.length >= 64 && data.toString('latin1', 0, 2) === 'MZ') {
    const pe = data.readUInt32LE(0x3c);
    if (pe + 6 <= data.length && data.toString('latin1', pe, pe + 4) === 'PE\0\0') {
      return ['pe', data.readUInt16LE(pe + 4)];
    }
  }
  return null;
}

// Every platform's executable, checked against SHA256SUMS and its header.
function readAssets(dir) {
  const sums = readSums(path.join(dir, 'SHA256SUMS'));
  return PLATFORMS.map((p) => {
    const asset = 'sleepy-mcp-' + p.target + (p.ext || '');
    const listed = sums.get(asset) || [];
    if (!listed.length) die('SHA256SUMS has no entry for ' + asset);
    if (listed.length !== 1 || !/^[0-9a-f]{64}$/.test(listed[0])) {
      die('SHA256SUMS has no single valid entry for ' + asset);
    }
    let data;
    try {
      data = fs.readFileSync(path.join(dir, asset));
    } catch (e) {
      die('cannot read ' + asset + ': ' + e.message);
    }
    const got = crypto.createHash('sha256').update(data).digest('hex');
    if (got !== listed[0]) die('checksum mismatch for ' + asset + ' (SHA256SUMS ' + listed[0] + ', file ' + got + ')');
    const kind = header(data);
    if (!kind || kind[0] !== p.kind || kind[1] !== p.machine) {
      die(asset + ' is not an executable for ' + p.target + ' (expected ' + p.kind + ' machine 0x' +
          p.machine.toString(16) + ', found ' + (kind ? kind[0] + ' machine 0x' + kind[1].toString(16) : 'neither') + ')');
    }
    return { platform: p, asset, data, sha256: got };
  });
}

function json(value) {
  return JSON.stringify(value, null, 2) + '\n';
}

function write(file, data, mode) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, data);
  fs.chmodSync(file, mode || 0o644);
}

function packageName(p) {
  return SCOPE + '/sleepy-mcp-' + p.key;
}

function platformReadme(name, p, version) {
  return [
    '# ' + name,
    '',
    'The [sleepy-mcp](https://www.npmjs.com/package/sleepy-mcp) ' + version + ' executable for ' + p.label + '.',
    '',
    'Install `sleepy-mcp` instead: it depends on this package (npm installs only the one for your',
    'computer), checks the executable\'s SHA-256 and runs it. This package has no install scripts',
    'and does nothing on its own.',
    '',
    'The executable is `sleepy-mcp-' + p.target + (p.ext || '') + '` from the',
    '[GitHub release v' + version + '](https://github.com/jhammond045/sleepy-mcp/releases/tag/v' + version + ').',
    '',
  ].join('\n');
}

// npm pack DIR into dest; returns the tarball's path and integrity, after checking its file list.
function pack(dir, dest, expected) {
  const r = childProcess.spawnSync('npm', ['pack', dir, '--pack-destination', dest, '--json', '--ignore-scripts'], {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'inherit'],
  });
  if (r.error || r.status !== 0) die('npm pack ' + dir + ' failed' + (r.error ? ': ' + r.error.message : ''));
  // npm 11 prints a list, npm 12 an object keyed by package name.
  let info;
  try {
    const parsed = JSON.parse(r.stdout);
    info = Array.isArray(parsed) ? parsed[0] : Object.values(parsed)[0];
  } catch (e) {
    // Reported below.
  }
  if (!info || !Array.isArray(info.files) || !info.filename || !info.integrity) {
    die('npm pack ' + dir + ' did not describe its tarball: ' + r.stdout);
  }
  const files = info.files.map((f) => f.path).sort();
  if (JSON.stringify(files) !== JSON.stringify(expected.slice().sort())) {
    die('npm pack ' + dir + ' packed ' + files.join(', ') + '; expected ' + expected.join(', '));
  }
  return { tarball: path.join(dest, info.filename), integrity: info.integrity, files };
}

function main() {
  const opts = parseArgs(process.argv.slice(2));
  const version = opts.version;
  const out = path.resolve(opts.out);
  if (fs.existsSync(out) && fs.readdirSync(out).length) die(out + ' is not empty');
  const assets = readAssets(path.resolve(opts.assets));
  const template = JSON.parse(fs.readFileSync(path.join(HERE, 'package.json'), 'utf8'));
  const launcher = fs.readFileSync(path.join(HERE, 'bin', 'sleepy-mcp.js'));
  const readme = fs.readFileSync(path.join(HERE, 'README.md'));
  const license = fs.readFileSync(path.join(HERE, 'LICENSE'));
  const common = {
    homepage: template.homepage,
    bugs: template.bugs,
    repository: template.repository,
    license: template.license,
    author: template.author,
  };

  const packages = [];
  const release = {
    version,
    source: 'https://github.com/jhammond045/sleepy-mcp/releases/tag/v' + version,
    platforms: {},
  };
  for (const a of assets) {
    const p = a.platform;
    const name = packageName(p);
    const file = 'bin/sleepy-mcp' + (p.ext || '');
    const dir = path.join(out, 'sleepy-mcp-' + p.key);
    const manifest = Object.assign({
      name,
      version,
      description: 'The sleepy-mcp executable for ' + p.label + '. Install sleepy-mcp, which uses it.',
    }, common, { os: [p.os], cpu: [p.cpu], files: [file] });
    write(path.join(dir, 'package.json'), json(manifest));
    write(path.join(dir, file), a.data, 0o755);
    write(path.join(dir, 'README.md'), platformReadme(name, p, version));
    write(path.join(dir, 'LICENSE'), license);
    release.platforms[p.key] = { package: name, file, asset: a.asset, sha256: a.sha256 };
    packages.push({ name, version, dir, files: ['LICENSE', 'README.md', file, 'package.json'] });
  }

  const top = {};
  for (const [k, v] of Object.entries(template)) {
    if (k === 'private') continue;
    top[k] = k === 'version' ? version : v;
  }
  top.optionalDependencies = {};
  for (const a of assets) top.optionalDependencies[packageName(a.platform)] = version;
  const dir = path.join(out, 'sleepy-mcp');
  write(path.join(dir, 'package.json'), json(top));
  write(path.join(dir, 'bin', 'sleepy-mcp.js'), launcher, 0o755);
  write(path.join(dir, 'lib', 'release.json'), json(release));
  write(path.join(dir, 'README.md'), readme);
  write(path.join(dir, 'LICENSE'), license);
  packages.push({
    name: top.name, version, dir,
    files: ['LICENSE', 'README.md', 'bin/sleepy-mcp.js', 'lib/release.json', 'package.json'],
  });

  if (opts.pack) {
    const tarballs = path.join(out, 'tarballs');
    fs.mkdirSync(tarballs, { recursive: true });
    for (const p of packages) Object.assign(p, pack(p.dir, tarballs, p.files));
  }
  write(path.join(out, 'packages.json'), json(packages));
  for (const p of packages) {
    process.stdout.write(p.name + '@' + p.version + '  ' + (p.tarball ? path.basename(p.tarball) + '  ' + p.integrity : p.dir) + '\n');
  }
  for (const a of assets) process.stdout.write(a.sha256 + '  ' + a.asset + '\n');
}

main();
