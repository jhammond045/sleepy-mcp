#!/usr/bin/env node
// Publishes what `node npm/build.js --pack --out OUT` made, in its order: the five platform
// packages first, then sleepy-mcp, which depends on them at the same version.
//
//   node npm/publish.js OUT [--dry-run]
//
// Each tarball is published with `npm publish TARBALL --access public --tag TAG --provenance`;
// TAG is `latest`, or `next` for a prerelease (X.Y.Z-...). The registry and the credentials are
// npm's own configuration (.github/workflows/npm.yml sets them up).
//
// Safe to run again after a partial failure: a version already on the registry is skipped when it
// holds the same files as the tarball here (byte for byte, after unpacking both: another npm or zlib
// may compress the same files differently), and stops the run when it does not, because a
// published version can never be replaced. --dry-run checks the registry the same way and runs
// `npm publish --dry-run`, without provenance (that needs GitHub Actions' OIDC token).
'use strict';

const childProcess = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');

const USAGE = 'usage: node npm/publish.js OUT [--dry-run]';

function say(text) {
  process.stderr.write('npm/publish.js: ' + text + '\n');
}

function die(text) {
  say(text);
  process.exit(1);
}

function npm(args, stdio) {
  const r = childProcess.spawnSync('npm', args, { encoding: 'utf8', stdio: stdio || ['ignore', 'pipe', 'pipe'] });
  if (r.error) die('cannot run npm: ' + r.error.message);
  return r;
}

// The registry's integrity for name@version, or null when that version is not published.
function published(spec) {
  const r = npm(['view', spec, 'dist.integrity']);
  if (r.status === 0) return r.stdout.trim() || null;
  if (/\bE404\b/.test(r.stderr)) return null;
  return die('npm view ' + spec + ' failed:\n' + r.stderr);
}

// {relative path: "mode sha256"} for every file under the tarball's package/ directory.
function files(tarball, scratch) {
  const into = fs.mkdtempSync(path.join(scratch, 'x'));
  const r = childProcess.spawnSync('tar', ['-xzf', tarball, '-C', into], { stdio: ['ignore', 'ignore', 'inherit'] });
  if (r.error || r.status !== 0) die('cannot unpack ' + tarball);
  const found = {};
  const walk = (dir) => {
    for (const name of fs.readdirSync(dir).sort()) {
      const p = path.join(dir, name);
      const st = fs.lstatSync(p);
      if (st.isDirectory()) {
        walk(p);
      } else {
        const hash = crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex');
        found[path.relative(into, p).split(path.sep).join('/')] = (st.mode & 0o111 ? 'x ' : '- ') + hash;
      }
    }
  };
  walk(into);
  return found;
}

// Whether the published spec holds the same files as our tarball.
function sameFiles(spec, tarball, scratch) {
  const dest = fs.mkdtempSync(path.join(scratch, 'registry'));
  const r = npm(['pack', spec, '--pack-destination', dest, '--json', '--ignore-scripts']);
  if (r.status !== 0) die('cannot download ' + spec + ':\n' + r.stderr);
  const names = fs.readdirSync(dest).filter((n) => n.endsWith('.tgz'));
  if (names.length !== 1) die('npm pack ' + spec + ' left ' + names.length + ' tarballs');
  const theirs = files(path.join(dest, names[0]), scratch);
  const ours = files(tarball, scratch);
  return JSON.stringify(theirs) === JSON.stringify(ours);
}

function main() {
  const args = process.argv.slice(2);
  const dryRun = args.indexOf('--dry-run') >= 0;
  const rest = args.filter((a) => a !== '--dry-run');
  if (rest.length !== 1 || rest[0].startsWith('-')) die(USAGE);
  let packages;
  try {
    packages = JSON.parse(fs.readFileSync(path.join(rest[0], 'packages.json'), 'utf8'));
  } catch (e) {
    die('cannot read ' + path.join(rest[0], 'packages.json') + ': ' + e.message);
  }
  const version = packages.length ? packages[0].version : '';
  if (!packages.length || packages.some((p) => p.version !== version || !p.tarball || !p.integrity)) {
    die('packages.json must list packed packages (npm/build.js --pack), all of one version');
  }
  if (packages[packages.length - 1].name !== 'sleepy-mcp') die('sleepy-mcp must be published last');
  const tag = version.indexOf('-') >= 0 ? 'next' : 'latest';
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'sleepy-mcp-publish-'));
  process.on('exit', () => fs.rmSync(scratch, { recursive: true, force: true }));
  for (const p of packages) {
    const spec = p.name + '@' + p.version;
    const there = published(spec);
    if (there && there === p.integrity) {
      say(spec + ' is already published, same tarball: skipped');
      continue;
    }
    if (there) {
      if (sameFiles(spec, p.tarball, scratch)) {
        say(spec + ' is already published with the same files: skipped');
        continue;
      }
      die(spec + ' is already published with different files, and a published version cannot be ' +
          'replaced. Stopped before publishing anything after it. Investigate before releasing a new version.');
    }
    const cmd = ['publish', p.tarball, '--access', 'public', '--tag', tag, dryRun ? '--dry-run' : '--provenance'];
    say('npm ' + cmd.join(' '));
    if (npm(cmd, 'inherit').status !== 0) die('npm publish ' + spec + ' failed');
  }
  say(dryRun ? 'dry run complete: nothing was published' : 'published ' + packages.length + ' packages at ' + version + ' (tag ' + tag + ')');
}

main();
