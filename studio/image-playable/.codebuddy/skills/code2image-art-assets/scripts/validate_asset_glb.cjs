// Khronos glTF Validator wrapper; install validator in an isolated runtime prefix.
const fs = require('node:fs');
const validator = require(process.env.ASSET_GLTF_VALIDATOR || 'gltf-validator');
validator.validateBytes(new Uint8Array(fs.readFileSync(process.argv[2])), { uri: process.argv[2], maxIssues: 100 }).then(report => {
  console.log(JSON.stringify(report));
  process.exitCode = report.issues.numErrors ? 2 : 0;
}).catch(error => { console.error(error.message); process.exitCode = 2; });
