import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'

const root = fileURLToPath(new URL('../', import.meta.url))
const pkg = JSON.parse(await readFile(join(root, 'package.json'), 'utf8'))
assert.equal(pkg.name, 'dsh-hcl-mcp')
assert.notEqual(pkg.version, '0.0.0')
assert.equal(pkg.dsh.bundle.patch, './cordis.patch.yml')
const patch = await readFile(join(root, 'cordis.patch.yml'), 'utf8')
assert.ok(patch.includes('name: ' + pkg.name))
assert.equal(pkg.scripts.postinstall, undefined)
const executable = process.platform === 'win32' ? 'cmd.exe' : 'npm'
// No user-controlled shell text: the Windows command is a fixed npm invocation.
const args = process.platform === 'win32' ? ['/d', '/s', '/c', 'npm.cmd pack --ignore-scripts --dry-run --json'] : ['pack', '--ignore-scripts', '--dry-run', '--json']
const packed = spawnSync(executable, args, {cwd: root, encoding: 'utf8', windowsHide: true, timeout: 60000})
assert.equal(packed.status, 0, packed.stderr)
const info = JSON.parse(packed.stdout)[0]
const paths = new Set(info.files.map(item => item.path))
assert.ok(!paths.has('docs/UNATTENDED_LAB_PLAN.md'), 'Local planning draft must not be distributed')
for (const file of ['index.js', 'package.json', 'cordis.patch.yml', 'dsh/launcher.mjs',
  'dsh/runtime.mjs', 'dsh/mutex.ps1', 'dsh/archive.ps1', 'src/hcl_mcp/server.py',
  'dsh/maintenance.mjs', 'dsh/maintenance.py', 'dsh/connection.mjs',
  'src/hcl_mcp/__main__.py', 'src/hcl_mcp/command_reference.yaml',
  'src/hcl_mcp/lab_runs.py', 'src/hcl_mcp/lab_models.py', 'src/hcl_mcp/lab_scenarios.py',
  'src/hcl_mcp/lab_project.py', 'src/hcl_mcp/hcl_runtime.py',
  'src/hcl_mcp/project_catalog.py', 'src/hcl_mcp/project_files.py', 'examples/campus-5.10.4.json',
  'src/hcl_mcp/project_builder.py', 'src/hcl_mcp/project_models.py',
  'docs/NATIVE_PROJECTS.md', 'examples/native-topology.json',
  'pyproject.toml', 'uv.lock', 'examples/demo.lab.yaml']) {
  assert.ok(paths.has(file), 'Missing required package file: ' + file)
}
for (const path of paths) {
  assert.ok(!/(^|\/)(?:\.hcl-mcp|\.demo-state|\.venv|\.tools|node_modules|__pycache__)(\/|$)/.test(path), path)
  assert.ok(!/\.(?:pyc|key|pem|db|bin|log)$/.test(path), path)
}
console.log(JSON.stringify({name: pkg.name, version: pkg.version, files: paths.size,
  bundle_valid: true, runtime_files_complete: true, private_state_excluded: true, local_draft_excluded: true,
  packed_bytes: info.size, unpacked_bytes: info.unpackedSize}))
