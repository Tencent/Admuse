/* Human-readable labels for tool names used by the session workbench. */
(function () {
  'use strict';
  const LABELS = {
    vision_analyze: '图像分析',
    image_generate: '生成图片',
    edit_image: '编辑图片',
    download_url: '下载素材',
    run_skill_script: '执行脚本',
    show_media: '展示产物',
    open_result_view: '交付产物',
    media_model_params: '查询参数',
    ask_user_question: '等待回答',
    TaskCreate: '任务规划',
    TaskUpdate: '任务进度',
    TaskList: '任务规划',
    TaskGet: '任务规划',
    Read: '文件操作',
    Write: '文件操作',
    Edit: '文件操作',
    MultiEdit: '文件操作',
    Glob: '文件操作',
    Grep: '文件操作',
    Bash: '文件操作',
    Skill: '加载技能',
    Agent: '子任务',
  };
  const BASIC = new Set(['Read', 'Write', 'Edit', 'MultiEdit', 'Glob', 'Grep', 'Bash',
    'NotebookEdit', 'bash_readonly', 'read_file', 'write_file', 'list_dir',
    'glob_files', 'grep_text']);

  function normalize(name) {
    const raw = String(name || '');
    return raw.replace(/^mcp__[^_]+__/, '');
  }

  function label(name) {
    const key = normalize(name);
    if (LABELS[key]) return LABELS[key];
    // A few tools are exposed with a namespace suffix.
    for (const k of Object.keys(LABELS)) {
      if (key === k || key.endsWith('__' + k)) return LABELS[k];
    }
    if (BASIC.has(key)) return '文件操作';
    return key ? key.replace(/_/g, ' ') : '执行操作';
  }

  function isBasic(name) { return BASIC.has(normalize(name)); }

  window.CbToolLabels = { labels: LABELS, label, normalize, isBasic, basicTools: BASIC };
})();
