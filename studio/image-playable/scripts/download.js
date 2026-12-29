#!/usr/bin/env node
/**
 * COS 文件下载工具（tcs /workspace/.scripts/download.js 的本仓等价实现）。
 *
 * CLI 契约与 tcs 完全一致（stdout 单行 JSON）：
 *   node download.js --file-key <fileKey> [--output <path>] [--dir <directory>]
 *   → {"success":true,"local_path":"...","file_key":"...","file_size":N}
 *
 * 差异：tcs 走后端预签名 URL（沙箱内无固定 COS 密钥）；本仓为同机进程，
 * 直接用公网 COS 域名（COS_BUCKET/COS_REGION 环境变量，由执行器注入）。
 * 用 https 模块而非 fetch（兼容 node 16 等旧版本运行时）。
 */
const path = require('path');
const fs = require('fs');
const https = require('https');

function parseArgs(argv) {
  const args = { fileKey: '', output: '', dir: '' };
  for (let i = 2; i < argv.length; i++) {
    const arg = argv[i];
    if ((arg === '--file-key' || arg === '-k') && i + 1 < argv.length) {
      args.fileKey = argv[++i];
    } else if ((arg === '--output' || arg === '-o') && i + 1 < argv.length) {
      args.output = argv[++i];
    } else if ((arg === '--dir' || arg === '-d') && i + 1 < argv.length) {
      args.dir = argv[++i];
    }
  }
  return args;
}

function fail(error, fileKey) {
  const out = { success: false, error, file_key: fileKey || '' };
  console.log(JSON.stringify(out));
  process.exit(1);
}

function download(url, outputPath) {
  return new Promise((resolve, reject) => {
    const req = https.get(url, { timeout: 10 * 60 * 1000 }, (resp) => {
      if (resp.statusCode === 301 || resp.statusCode === 302) {
        // 跟随一层重定向（COS 偶尔 301）
        return download(resp.headers.location, outputPath).then(resolve, reject);
      }
      if (resp.statusCode !== 200) {
        resp.resume();
        if (resp.statusCode === 404) return reject(Object.assign(new Error(`文件不存在`), { statusCode: 404 }));
        if (resp.statusCode === 403) return reject(Object.assign(new Error(`权限不足，无法访问文件`), { statusCode: 403 }));
        return reject(new Error(`下载失败：HTTP ${resp.statusCode}`));
      }
      const chunks = [];
      resp.on('data', (c) => chunks.push(c));
      resp.on('end', () => resolve(Buffer.concat(chunks)));
      resp.on('error', reject);
    });
    req.on('error', reject);
    req.on('timeout', () => { req.destroy(new Error('下载超时')); });
  });
}

async function main() {
  const args = parseArgs(process.argv);
  if (!args.fileKey) {
    fail('缺少必需参数 --file-key (-k)，请提供 COS fileKey');
  }
  const fileKey = String(args.fileKey).replace(/^cos:\/\//, '').replace(/^\/+/, '');
  if (!fileKey || fileKey.includes('..')) {
    fail('无效的 fileKey', fileKey);
  }

  const bucket = process.env.COS_BUCKET || '';
  const region = process.env.COS_REGION || 'ap-guangzhou';
  const url = `https://${bucket}.cos.${region}.myqcloud.com/${encodeURI(fileKey)}`;

  const outputPath = args.output
    ? path.resolve(args.output)
    : path.join(args.dir ? path.resolve(args.dir) : process.cwd(),
                path.basename(fileKey) || 'downloaded_file');
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });

  let buf;
  try {
    buf = await download(url, outputPath);
  } catch (err) {
    fail(err.message, fileKey);
  }
  fs.writeFileSync(outputPath, buf);
  console.log(JSON.stringify({
    success: true,
    local_path: outputPath,
    file_key: fileKey,
    file_size: buf.length,
  }));
}

main();
