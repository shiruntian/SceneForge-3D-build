  const envRows = [
    ["blender", "Blender", "blender_exe", "无头渲染与建模"],
    ["pipeline", "3D 加工管线", "pipeline_dir", "forge.py 重拓扑 / UV / 导出"],
    ["comfy", "ComfyUI 地址", "comfy_url", "本地图像生成服务"],
    ["comfy", "ComfyUI 目录", "comfy_dir", "用于一键启动"],
    ["ollama", "Ollama 地址", "ollama_url", "本地大模型规划"],
    ["hunyuan", "Hunyuan3D 地址", "hunyuan_url", "本地图生模型服务"],
    ["hunyuan", "Hunyuan3D 目录", "hunyuan_dir", "便携版启动脚本"],
    ["tripo", "Tripo Key", "tripo_key", "云端图生模型"],
    ["ue", "UE 编辑器", "ue_editor", "UnrealEditor.exe"],
    ["python", "Python", "python_exe", "运行 3d-pipeline"],
    ["", "工程根目录", "projects_root", "所有工程存放位置"],
  ];
/* ==========================================================================
   铸景 SceneForge — workbench frontend
   Vanilla modules, no build step. State comes from /api/projects/{id}; jobs are
   polled and every long action runs server-side with pause/resume.
   ========================================================================== */

const STEPS = [
  { n: 1, label: "场景图", hint: "生成并挑选一张场景图" },
  { n: 2, label: "简模白块", hint: "按场景图搭出白模体量" },
  { n: 3, label: "真实模型", hint: "把白块逐个替换成真实模型" },
  { n: 4, label: "零件批量", hint: "列出细节零件并批量建模" },
  { n: 5, label: "场景融合", hint: "把零件装进场景并调位置" },
  { n: 6, label: "引擎落地", hint: "生成 UE 工程、打光加雾上材质" },
];

const PROVIDER_SETS = {
  image: ["comfyui", "openai_image", "procedural_image"],
  llm: ["vision", "none", "ollama", "openai_chat"],
  model3d: ["procedural", "trellis", "hunyuan", "tripo"],
  engine: ["unreal"],
};

const PROVIDER_LABEL = {
  comfyui: "ComfyUI 本地",
  openai_image: "云端图像 API",
  procedural_image: "本地占位合成",
  ollama: "Ollama 本地",
  openai_chat: "云端对话 API",
  none: "本地规则布局",
  vision: "视觉模型（读场景图）",
  procedural: "本地程序化建模",
  hunyuan: "Hunyuan3D 本地",
  trellis: "TRELLIS.2 本地（原生 PBR）",
  tripo: "Tripo 云端",
  unreal: "Unreal Engine",
};

const STYLE_RATIOS = ["16:9", "21:9", "3:2", "1:1", "9:16", "2:3"];

const state = {
  settings: null,
  projects: [],
  project: null,
  step: 1,
  tab: "params",
  env: null,
  envBusy: false,
  dockOpen: false,
  lastJob: null,
  busy: false,
};

const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtTime(sec) {
  if (!sec && sec !== 0) return "—";
  const s = Math.max(0, Math.round(sec));
  if (s < 60) return s + "s";
  const m = Math.floor(s / 60);
  const r = s % 60;
  return m + "m" + String(r).padStart(2, "0") + "s";
}

function fmtAgo(ts) {
  if (!ts) return "—";
  const diff = Date.now() / 1000 - ts;
  if (diff < 60) return "刚刚";
  if (diff < 3600) return Math.floor(diff / 60) + " 分钟前";
  if (diff < 86400) return Math.floor(diff / 3600) + " 小时前";
  return Math.floor(diff / 86400) + " 天前";
}

const ACCENTS = [
  { key: "ember", label: "琥珀", color: "#ff7a45" },
  { key: "gold", label: "暖金", color: "#e8b447" },
  { key: "teal", label: "青绿", color: "#45c6ae" },
  { key: "sky", label: "天蓝", color: "#54a6e0" },
  { key: "violet", label: "紫罗兰", color: "#9d82e6" },
  { key: "rose", label: "玫红", color: "#e0708c" },
  { key: "mono", label: "中性", color: "#ededed" },
];

const TEXTS = [
  { key: "normal", label: "标准" },
  { key: "soft", label: "柔和" },
  { key: "high", label: "高对比" },
  { key: "warm", label: "暖米白" },
];

function appearance() {
  const ui = (state.settings && state.settings.ui) || {};
  const ap = ui.appearance || {};
  return {
    mode: ap.mode || "dark",
    accent: ap.accent || "ember",
    text: ap.text || "normal",
  };
}

function setAppearance(patch) {
  const next = { ...appearance(), ...patch };
  state.settings.ui = { ...(state.settings.ui || {}), appearance: next };
  return next;
}

function resolvedMode(ap) {
  if (ap.mode === "system") {
    return window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  }
  return ap.mode === "light" ? "light" : "dark";
}

function applyTheme() {
  const ap = appearance();
  const mode = resolvedMode(ap);
  const root = document.documentElement;
  root.dataset.mode = mode;
  root.dataset.accent = ap.accent;
  root.dataset.text = ap.text;
  try { localStorage.setItem("sf-appearance", JSON.stringify({ ...ap })); } catch (e) { /* private mode */ }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", mode === "light" ? "#f5f3ef" : "#0a0c0e");
}

function fileUrl(rel) {
  if (!rel) return "";
  if (/^https?:/.test(rel)) return rel;
  return "/api/file?pid=" + encodeURIComponent(state.project ? state.project.id : "") + "&p=" + encodeURIComponent(rel);
}

// --------------------------------------------------------------------- toast
function toast(title, sub, kind) {
  const host = $("#toasts");
  const el = document.createElement("div");
  el.className = "toast " + (kind || "");
  el.innerHTML = "<div>" + esc(title) + "</div>" + (sub ? '<div class="t-sub">' + esc(sub) + "</div>" : "");
  host.appendChild(el);
  setTimeout(() => {
    el.style.transition = "opacity .3s ease, transform .3s ease";
    el.style.opacity = "0";
    el.style.transform = "translateY(8px)";
    setTimeout(() => el.remove(), 320);
  }, kind === "err" ? 7000 : 3600);
}

// ----------------------------------------------------------------------- api
async function api(path, method, body) {
  const res = await fetch(path, {
    method: method || "GET",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  const text = await res.text();
  try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
  if (!res.ok) {
    const msg = (data && (data.detail || data.message)) || ("请求失败 " + res.status);
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data;
}

const P = (suffix) => "/api/projects/" + encodeURIComponent(state.project.id) + suffix;

// ------------------------------------------------------------------- boot up
async function boot() {
  try {
    const s = await api("/api/settings");
    state.settings = s.settings;
    applyTheme();
    const list = await api("/api/projects");
    state.projects = list.projects;
    const params = new URLSearchParams(location.search);
    const wanted = params.get("project") || (state.settings.ui && state.settings.ui.active_project) || null;
    const first = state.projects.find((p) => p.id === wanted) || state.projects[0];
    if (first) await openProject(first.id, true);
    const wantStep = Number(params.get("step") || 0);
    if (wantStep >= 1 && wantStep <= 6) state.step = wantStep;
    renderAll();
    detectEnv();
  } catch (err) {
    toast("无法连接后端", String(err.message || err), "err");
  }
  const media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;
  if (media && media.addEventListener) media.addEventListener("change", () => applyTheme());
  setInterval(tick, 1200);
  setInterval(refreshProjects, 6000);
  refreshResources();
  setInterval(refreshResources, 10000);
}

async function detectEnv() {
  state.envBusy = true;
  renderEnv();
  try {
    const res = await api("/api/env/detect", "POST", {});
    state.env = res.entries;
  } catch (err) {
    toast("环境检测失败", String(err.message || err), "err");
  } finally {
    state.envBusy = false;
    renderEnv();
    // keep an open settings sheet in sync when detection finishes late
    if (!$("#modalRoot").hidden && $("#stDetect")) openSettings();
  }
}

async function refreshProjects() {
  try {
    const list = await api("/api/projects");
    state.projects = list.projects;
    renderRail();
  } catch { /* offline is fine, keep last state */ }
}

async function openProject(pid, silent) {
  const project = await api("/api/projects/" + encodeURIComponent(pid));
  const prevStep = state.project && state.project.id === pid ? state.step : null;
  state.project = project;
  const active = STEPS.find((s) => project.steps_view.find((v) => v.n === s.n && v.status === "running"));
  state.step = prevStep || (active ? active.n : nextStepFor(project));
  if (!silent) {
    state.settings.ui = { ...(state.settings.ui || {}), active_project: pid };
    api("/api/settings", "PUT", { settings: state.settings }).catch(() => {});
  }
  state.sig = "";
  state.inspSig = "";
  renderAll(true);
}

function nextStepFor(project) {
  const view = project.steps_view || [];
  const running = view.find((v) => v.status === "running");
  if (running) return running.n;
  const pending = view.find((v) => v.status !== "done");
  if (pending) return pending.n;
  return 6;
}

async function tick() {
  if (!state.project) return;
  try {
    const project = await api("/api/projects/" + encodeURIComponent(state.project.id));
    const prevJob = state.project.active_job;
    state.project = project;
    // follow a running job's step
    if (project.active_job && !prevJob) {
      state.step = project.active_job.step;
      state.dockOpen = false;
    }
    notifyJobChange(prevJob, project.active_job);
    renderAll();
  } catch { /* keep going */ }
}

function notifyJobChange(prev, next) {
  if (prev && !next) {
    if (prev.status === "done") {
      if (prev.kind === "auto") {
        state.step = 6;
        toast("成片完成", "已生成交付体检，去第 6 步看分数与下一步", "ok");
      } else {
        toast("任务完成", prev.title, "ok");
      }
    }
    else if (prev.status === "error") toast("任务失败", (prev.error || "").slice(0, 160), "err");
    else if (prev.status === "cancelled") toast("任务已中断", prev.title);
  }
}

// ------------------------------------------------------------------- render
async function setStepParam(step, key, value) {
  const cfg = state.settings.steps[String(step)];
  if (!cfg) return;
  cfg[key] = value;
  await saveSettings();
  renderAll(true);
}

function signature() {
  const p = state.project;
  if (!p) return "none";
  const job = p.active_job;
  const cfg = state.settings ? state.settings.steps[String(state.step)] : {};
  return JSON.stringify({
    step: state.step,
    job: job ? [job.id, job.status, job.percent, job.message, (job.log || []).length] : null,
    images: (p.images || []).map((i) => [i.id, i.file, i.offset]),
    sel: p.selected_image ? p.selected_image.id : null,
    block: p.blockout ? [p.blockout.preview, p.blockout.objects] : null,
    layout: (p.layout && p.layout.objects ? p.layout.objects.length : 0) + ":" + (p.layout && p.layout.source),
    models: (p.models || []).map((m) => [m.id, m.status, m.preview, m.faces]),
    mpreview: p.models_preview ? p.models_preview.preview : null,
    parts: (p.parts || []).map((x) => [x.id, x.status, x.duration, x.preview, x.name, x.placement]),
    integrated: p.integrated ? [p.integrated.preview, p.integrated.object_count, (p.integrated.views || []).length] : null,
    engine: p.engine ? [p.engine.status, p.engine.dir, p.engine.result ? 1 : 0] : null,
    audit: p.audit ? [p.audit.score, p.audit.grade, p.audit.updated_at, p.audit.blockers] : null,
    steps: (p.steps_view || []).map((v) => [v.n, v.status, v.summary, v.locked, v.error]),
    cfg: [cfg.provider, cfg.model, cfg.count, cfg.ratio, cfg.style_spread, cfg.object_limit, cfg.multi_view, cfg.aux_views, cfg.faces, cfg.use_texture, cfg.use_pipeline, cfg.limit, cfg.time_of_day, cfg.light_intensity, cfg.fog_density, cfg.roughness, cfg.fog_color, cfg.project_name, cfg.extra_prompt],
    env: state.env ? state.env.map((e) => e.key + "=" + e.status).join(",") : "?",
  });
}

function inspectorSignature() {
  const p = state.project;
  if (!p) return "none";
  const view = (p.steps_view || []).find((v) => v.n === state.step) || {};
  return JSON.stringify({
    tab: state.tab,
    step: state.step,
    view: [view.status, view.summary, view.error, view.updated_at, view.stale_from],
    jobs: (p.jobs || []).length,
    name: p.name,
    desc: p.description,
    cfg: state.settings ? state.settings.steps[String(state.step)] : null,
  });
}

let lastGpuAt = 0;
function maybeRefreshResources() {
  const now = Date.now();
  if (now - lastGpuAt < 8000) return;
  lastGpuAt = now;
  refreshResources();
}

function renderAll(force) {
  renderRail();
  renderHeader();
  renderStepper();
  renderProblems();
  maybeRefreshResources();
  renderEnv();
  const sig = signature();
  if (force || sig !== state.sig) {
    state.sig = sig;
    renderPanel();
    renderDock();
  }
  const isig = inspectorSignature();
  if (force || isig !== state.inspSig) {
    state.inspSig = isig;
    renderInspector();
  }
}

function renderRail() {
  const host = $("#projectList");
  $("#projCount").textContent = String(state.projects.length);
  if (!state.projects.length) {
    host.innerHTML = '<div class="rail-hint" style="padding:8px 4px">还没有工程。点右上角「新建工程」开始。</div>';
    return;
  }
  host.innerHTML = state.projects.map((p) => {
    const dots = (p.steps || []).map((s) => {
      const cls = s.status === "running" ? "run" : s.status === "done" ? "done" : s.status === "stale" ? "stale" : "";
      return '<i class="' + cls + '"></i>';
    }).join("");
    const on = state.project && state.project.id === p.id ? " is-on" : "";
    return (
      '<div class="project-wrap">' +
        '<button class="project-card' + on + '" data-action="open-project" data-pid="' + p.id + '">' +
          '<div class="pc-name">' + esc(p.name) + "</div>" +
          '<div class="pc-desc">' + esc(p.description || "（无描述）") + "</div>" +
          '<div class="pc-foot"><span class="pc-pct">' + p.overall + '%</span><span class="pc-dots">' + dots + "</span></div>" +
        "</button>" +
        '<button class="pc-del" data-action="delete-project" data-pid="' + p.id + '" title="删除工程">✕</button>' +
      "</div>"
    );
  }).join("");
}

function renderHeader() {
  const p = state.project;
  const autoBtn = $("#autoBtn");
  if (autoBtn) {
    autoBtn.disabled = !p;
    autoBtn.style.display = p ? "" : "none";
    autoBtn.title = p ? "自动选择档位并跑完六步，最后生成交付体检" : "先建一个工程";
  }
  $("#overallHair").style.width = (p ? p.overall : 0) + "%";
  if (!p) {
    $("#stageName").textContent = "还没有工程";
    $("#stageDesc").textContent = "描述一个场景，六步把它变成可进引擎的资产。";
    $("#crumb").textContent = "未选择工程";
    $("#overallPct").innerHTML = '0<small>%</small>';
    $("#ringFill").style.strokeDashoffset = 113.1;
    $("#overallLabel").textContent = "未开始";
    $("#overallSub").textContent = "0 / 6 步完成";
    return;
  }
  $("#stageName").innerHTML = esc(p.name) + '<span class="tag">' + esc(p.id) + "</span>";
  $("#stageDesc").textContent = p.description || "（还没有描述，可在右侧「本步参数」里补充）";
  $("#crumb").textContent = p.name + " · " + p.id;
  const done = (p.steps_view || []).filter((s) => s.status === "done").length;
  $("#overallPct").innerHTML = p.overall + "<small>%</small>";
  $("#ringFill").style.strokeDashoffset = String(113.1 - (113.1 * p.overall) / 100);
  $("#overallLabel").textContent = p.overall >= 100 ? "全部完成" : done ? "进行中" : "未开始";
  $("#overallSub").textContent = done + " / 6 步完成";
}

function renderProblems() {
  const host = $("#problems");
  if (!host) return;
  const p = state.project;
  const items = (p && p.problems) || [];
  if (!items.length) {
    host.hidden = true;
    host.innerHTML = "";
    return;
  }
  const shown = items.slice(-4);
  host.hidden = false;
  host.innerHTML =
    '<div class="prob-head"><b>' + items.length + " 项需要处理</b>" +
      '<span class="prob-sub">这些项目已记录在工程里，不会静默跳过</span>' +
    "</div>" +
    '<ul class="prob-list">' +
      shown.map((x) => {
        const step = STEPS.find((s) => s.n === Number(x.step));
        return '<li><span class="prob-tag">' + esc(step ? step.label : "步骤 " + x.step) + "</span>" +
          esc(x.message) + "</li>";
      }).join("") +
    "</ul>" +
    (items.length > shown.length ? '<div class="prob-more">还有 ' + (items.length - shown.length) + " 项，见右侧任务记录</div>" : "");
}

let gpuTimer = 0;
async function refreshResources() {
  const chip = $("#gpuChip");
  if (!chip) return;
  if (!chip.textContent || chip.textContent === "显存 —") chip.textContent = "显存 …";
  // never leave the chip mid-state if the measurement stalls
  setTimeout(() => {
    if (chip.textContent === "显存 …") chip.textContent = "显存 —";
  }, 5000);
  try {
    const res = await api("/api/resources?light=1");
    const vram = res.vram;
    if (!vram) {
      chip.textContent = "";
      chip.className = "gpu-chip";
      return;
    }
    const pct = Math.round((vram.used_mib / Math.max(1, vram.total_mib)) * 100);
    chip.textContent = "显存 " + (vram.used_mib / 1024).toFixed(1) + "/" + (vram.total_mib / 1024).toFixed(0) + " GB";
    chip.className = "gpu-chip" + (pct >= 85 ? " is-hot" : pct >= 55 ? " is-warm" : "");
    chip.title = "已用 " + vram.used_mib + " MiB，剩余 " + vram.free_mib + " MiB（nvidia-smi 实测）" +
      (res.last && res.last.want ? " · 上次切换：" + res.last.want : "");
  } catch {
    chip.textContent = "";
  }
}

function renderStepper() {
  const host = $("#stepper");
  const view = state.project ? state.project.steps_view : [];
  host.innerHTML = STEPS.map((s) => {
    const v = view.find((x) => x.n === s.n) || { status: "idle", locked: true };
    const isActive = state.step === s.n;
    const cls = ["step"];
    if (v.status === "done") cls.push("is-done");
    if (v.status === "stale") cls.push("is-stale");
    if (v.status === "running") cls.push("is-active");
    if (isActive) cls.push("is-active");
    if (v.locked && v.status !== "done") cls.push("is-locked");
    return (
      '<li class="' + cls.join(" ") + '" data-action="goto-step" data-step="' + s.n + '" title="' + esc(s.hint) + '">' +
        '<span class="dot">' + (v.status === "done" ? "✓" : s.n) + "</span>" +
        '<span class="lbl">' + s.label + "</span>" +
      "</li>"
    );
  }).join("");
}

function renderPanel() {
  const host = $("#panel");
  const p = state.project;
  if (!p) {
    host.innerHTML = emptyPanel();
    bindStarters();
    return;
  }
  const view = (p.steps_view || []).find((v) => v.n === state.step) || {};
  if (view.locked && view.status !== "done" && view.status !== "stale" && !(state.step === 1)) {
    host.innerHTML = lockedPanel(view);
    return;
  }
  const renderers = { 1: panel1, 2: panel2, 3: panel3, 4: panel4, 5: panel5, 6: panel6 };
  if (host.dataset.step !== String(state.step)) {
    host.scrollTop = 0;
    host.dataset.step = String(state.step);
  }
  host.innerHTML = renderers[state.step]();
}

function emptyPanel() {
  const starters = [
    { name: "雾隐林间遗迹", desc: "雾气弥漫的古老森林遗迹，断裂的石柱与拱门被苔藓覆盖，远处有薄雾中的神殿轮廓，地面散落碎石与木箱，光线从树冠间隙斜射下来" },
    { name: "赛博夜市街角", desc: "雨夜的赛博朋克街角，霓虹招牌层层叠叠，湿漉漉的路面反射灯光，两侧是密集的店铺与管线，巷口堆着集装箱与油桶" },
    { name: "雪山木屋", desc: "积雪覆盖的山间木屋，屋顶压着厚雪，门口堆着木柴与雪橇，远处是雾中的雪松林与淡蓝色山脊，黄昏的暖光落在窗上" },
  ];
  return (
    '<div class="empty-state">' +
      "<h2>先建一个工程</h2>" +
      "<p>工程会保存到本地文件夹：场景图、场景模型、零件、融合结果、纹理和临时备份分开存放，任一步暂停后都能从断点继续。</p>" +
      '<div class="starters">' +
      starters.map((s, i) => (
        '<button class="starter" data-action="starter" data-idx="' + i + '">' +
          '<span class="st-icon">' + icon("spark") + "</span>" +
          '<span><span class="st-title">' + esc(s.name) + '</span><span class="st-desc">' + esc(s.desc.slice(0, 46)) + "…</span></span>" +
          '<span class="st-go">→</span>' +
        "</button>"
      )).join("") +
      "</div></div>"
  );
}

function bindStarters() {
  $$("[data-action=starter]", $("#panel")).forEach((el) => {
    el.addEventListener("click", () => openNewProject(BRIEFS[Number(el.dataset.idx)]));
  });
}

const BRIEFS = [
  { name: "雾隐林间遗迹", description: "雾气弥漫的古老森林遗迹，断裂的石柱与拱门被苔藓覆盖，远处有薄雾中的神殿轮廓，地面散落碎石与木箱，光线从树冠间隙斜射下来" },
  { name: "赛博夜市街角", description: "雨夜的赛博朋克街角，霓虹招牌层层叠叠，湿漉漉的路面反射灯光，两侧是密集的店铺与管线，巷口堆着集装箱与油桶" },
  { name: "雪山木屋", description: "积雪覆盖的山间木屋，屋顶压着厚雪，门口堆着木柴与雪橇，远处是雾中的雪松林与淡蓝色山脊，黄昏的暖光落在窗上" },
];

function lockedPanel(view) {
  return (
    '<div class="step-locked">' +
      '<span class="lk-icon">' + icon("lock") + "</span>" +
      "<div><b>这一步还不能开始</b><div class=\"small muted\" style=\"margin-top:3px\">" + esc(view.lock_reason || "请先完成上一步") + "</div></div>" +
    "</div>"
  );
}

// ---------------------------------------------------------------- shared bits
function icon(name) {
  const icons = {
    spark: '<svg viewBox="0 0 16 16" width="15" height="15"><path d="M8 1.6l1.5 4.2 4.2 1.5-4.2 1.5L8 13l-1.5-4.2L2.3 7.3l4.2-1.5L8 1.6z" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>',
    lock: '<svg viewBox="0 0 16 16" width="15" height="15"><rect x="3.2" y="7" width="9.6" height="6.6" rx="1.6" fill="none" stroke="currentColor" stroke-width="1.2"/><path d="M5.4 7V5.2a2.6 2.6 0 0 1 5.2 0V7" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>',
    check: '<svg viewBox="0 0 16 16"><path d="M3.4 8.4l3 3 6-6.6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    open: '<svg viewBox="0 0 16 16"><path d="M6 3.5H3.5v9h9V10" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M9 3.5h3.5V7M12.4 3.6L7.4 8.6" fill="none" stroke="currentColor" stroke-width="1.3"/></svg>',
    refresh: '<svg viewBox="0 0 16 16"><path d="M13 8a5 5 0 1 1-1.6-3.7M13 3v3.2h-3.2" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/></svg>',
    play: '<svg viewBox="0 0 16 16"><path d="M5 3.6l7 4.4-7 4.4z" fill="currentColor"/></svg>',
    pause: '<svg viewBox="0 0 16 16"><rect x="4" y="3.4" width="2.6" height="9.2" fill="currentColor"/><rect x="9.4" y="3.4" width="2.6" height="9.2" fill="currentColor"/></svg>',
    trash: '<svg viewBox="0 0 16 16"><path d="M3.6 5h8.8M6.4 5V3.6h3.2V5M5 5l.6 8h4.8l.6-8" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>',
    edit: '<svg viewBox="0 0 16 16"><path d="M3.4 12.6l.4-2.4 7-7 2 2-7 7-2.4.4z" fill="none" stroke="currentColor" stroke-width="1.2"/></svg>',
    plus: '<svg viewBox="0 0 16 16"><path d="M8 3v10M3 8h10" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>',
    dots: '<svg viewBox="0 0 16 16"><circle cx="3.6" cy="8" r="1.1" fill="currentColor"/><circle cx="8" cy="8" r="1.1" fill="currentColor"/><circle cx="12.4" cy="8" r="1.1" fill="currentColor"/></svg>',
    chevron: '<svg viewBox="0 0 16 16"><path d="M4.6 6.4L8 9.8l3.4-3.4" fill="none" stroke="currentColor" stroke-width="1.3"/></svg>',
    search: '<svg viewBox="0 0 16 16"><circle cx="7" cy="7" r="4.2" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M10.2 10.2L13.4 13.4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>',
  };
  const svg = icons[name] || "";
  return svg.replace("<svg ", '<svg width="14" height="14" ');
}

function pill(status, label) {
  const map = { done: "完成", running: "进行中", error: "失败", stale: "待更新", idle: "未开始", planned: "已规划", paused: "已暂停", interrupted: "已中断", cancelled: "已中断" };
  const cls = ["done", "running", "error", "stale", "planned", "paused", "interrupted", "cancelled"].includes(status) ? status : "idle";
  return '<span class="pill ' + cls + '"><i></i>' + esc(label || map[status] || status) + "</span>";
}

function providerSelect(step, kind) {
  const cfg = state.settings.steps[String(step)];
  const options = PROVIDER_SETS[kind].map((key) => {
    const sel = cfg.provider === key ? " selected" : "";
    return '<option value="' + key + '"' + sel + ">" + esc(PROVIDER_LABEL[key]) + "</option>";
  }).join("");
  return (
    '<select class="select" data-action="set-provider" data-step="' + step + '" style="width:auto;min-width:132px">' +
      options +
    "</select>"
  );
}

function modelChoices(step) {
  const cfg = state.settings.steps[String(step)];
  const env = envMap();
  if (cfg.provider === "comfyui") {
    const list = (env.comfy && env.comfy.checkpoints) || [state.settings.env.comfy_dir ? "sd_xl_base_1.0.safetensors" : ""];
    return list.filter(Boolean);
  }
  if (cfg.provider === "ollama") return (env.ollama && env.ollama.models) || ["qwen3-4b-nothink:latest"];
  if (cfg.provider === "openai_chat") return [state.settings.providers.openai_chat.model || "gpt-4o-mini"];
  if (cfg.provider === "vision") return [state.settings.providers.vision.model || "deepseek-flash"];
  if (cfg.provider === "openai_image") return [state.settings.providers.openai_image.model || "gpt-image-1"];
  if (cfg.provider === "tripo") return ["v2.5"];
  return [];
}

function modelSelect(step) {
  const cfg = state.settings.steps[String(step)];
  const choices = modelChoices(step);
  if (!choices.length) {
    return '<span class="pill idle">本地无需选择模型</span>';
  }
  const current = cfg.model || choices[0];
  return (
    '<select class="select" data-action="set-model" data-step="' + step + '" style="width:auto;max-width:260px">' +
      choices.map((m) => '<option value="' + esc(m) + '"' + (m === current ? " selected" : "") + ">" + esc(m) + "</option>").join("") +
    "</select>"
  );
}

function modelBar(step, kind, note) {
  const view = (state.project.steps_view || []).find((v) => v.n === step) || {};
  const nextLabel = STEPS.find((s) => s.n === step + 1);
  const ready = view.status === "done" && nextLabel && !state.project.active_job;
  return (
    '<div class="card"><div class="card-body tight">' +
      '<div class="row wrap">' +
        '<span class="small muted" style="letter-spacing:.08em">本步模型</span>' +
        providerSelect(step, kind) +
        modelSelect(step) +
        '<span class="spacer"></span>' +
        (ready ? '<button class="btn small" data-action="goto-step" data-step="' + (step + 1) + '">下一步：' + nextLabel.label + " →</button>" : "") +
      "</div>" +
      '<div class="small muted" style="margin-top:6px">' +
        esc((step === 1 && state.settings.steps["1"].provider === "comfyui"
          ? "写实场景用 sd_xl_base，二次元用 animagine。"
          : "") + (note || "每步可单独选择本地或云端模型")) +
      "</div>" +
    "</div></div>"
  );
}

function stepMetaLine(view) {
  return (
    '<div class="row wrap small muted">' +
      pill(view.status) +
      "<span>" + esc(view.summary || "") + "</span>" +
      (view.updated_at ? "<span class=\"spacer\"></span><span>更新于 " + fmtAgo(view.updated_at) + "</span>" : "") +
    "</div>"
  );
}

// -------------------------------------------------------------------- panels

const IMAGE_DIMS = { "16:9": ["1024", "576"], "9:16": ["576", "1024"], "1:1": ["768", "768"], "4:3": ["896", "672"], "3:4": ["672", "896"], "3:2": ["1024", "672"], "2:3": ["672", "1024"], "21:9": ["1152", "512"] };

function comfyWarning(cfg) {
  if (cfg.provider !== "comfyui") return "";
  const env = envMap();
  const e = env.comfy;
  if (!state.env) return "";      // detection still running: say nothing
  if (e && e.status === "ok") {
    return '<div class="small muted" style="margin-bottom:10px">本机 SDXL · 约 ' + (cfg.steps || 20) + " 步 · 单张约 25–60s，9 张大约 4–9 分钟；每次「重新生成全部」都会换随机种子，得到新的一批图。任务可暂停。</div>";
  }
  return '<div class="notice" style="margin-bottom:10px"><b>ComfyUI 未连接</b>' +
    '<span>当前本步用的是 ComfyUI，但它没在运行，生成会直接报错而不会塞占位图。' +
    '<button class="btn small" data-action="start-comfy" style="margin-left:8px">启动 ComfyUI</button></span></div>';
}

function panel1() {
  const p = state.project;
  const images = p.images || [];
  const sel = p.selected_image;
  const cfg = state.settings.steps["1"];
  const job = activeJob(1);
  const tiles = images.map((img) => {
    const on = sel && (sel.id === img.id || (sel.file && sel.file === img.file)) ? " is-on" : "";
    return (
      '<button class="img-tile' + on + '" data-action="select-image" data-img="' + esc(img.id) + '">' +
        '<img src="' + fileUrl(img.file) + '" alt="' + esc("场景图 " + (img.index + 1)) + '" title="' + esc(img.prompt || "") + '">' +
        '<span class="tile-idx">' + String(img.index + 1).padStart(2, "0") + "</span>" +
        '<span class="tile-check">' + icon("check") + "</span>" +
        '<span class="tile-zoom" data-action="zoom-image" data-src="' + esc(img.file) + '" data-title="' + esc("场景图 " + (img.index + 1)) + '" title="放大查看">' + icon("search") + "</span>" +
        '<span class="tile-meta"><span>偏移 ' + Number(img.offset || 0).toFixed(2) + "</span>" +
          (img.duration ? '<span class="mono">' + Number(img.duration).toFixed(0) + "s</span>" : "") +
          '<span class="spacer"></span><span>' + esc(PROVIDER_LABEL[img.provider] || img.provider || "") + "</span></span>" +
      "</button>"
    );
  }).join("");

  const skeletons = job ? Array.from({ length: Math.max(0, (job.total || cfg.count) - images.length) }).map(() =>
    '<div class="img-tile" style="cursor:default"><div class="preview-ph" style="aspect-ratio:16/9">生成中…</div></div>').join("") : "";

  return (
    modelBar(1, "image", "本地 ComfyUI 或云端图像 API") +
    '<div class="card">' +
      '<div class="card-head">' +
        "<h3>场景图</h3>" +
        '<span class="sub">' + images.length + " 张 · " + esc(cfg.ratio) + " · " + esc((IMAGE_DIMS[cfg.ratio] || ["1024", "576"]).join("×")) + " · 风格扩散 " + Number(cfg.style_spread).toFixed(2) + "</span>" +
        '<span class="spacer"></span>' +
        (images.length ? '<button class="btn ghost small" data-action="open-folder" data-path="images/scene">打开目录</button>' : "") +
        '<button class="btn small" data-action="gen-images" data-force="1">' + (images.length ? "重新生成全部" : "生成场景图") + "</button>" +
      "</div>" +
      (sel
        ? '<div class="picked">' +
            '<span class="pk-label">当前选用</span>' +
            '<img src="' + fileUrl(sel.file) + '" alt="当前选用">' +
            '<span title="' + esc((sel.style || []).join(" · ")) + '"><span class="pk-meta">' + esc(sel.id) + " · seed " + esc(sel.seed) + " · " + esc(sel.ratio) + " · 偏移 " + Number(sel.offset || 0).toFixed(2) + "</span>" +
            '<div class="small muted">' + esc(PROVIDER_LABEL[sel.provider] || sel.provider || "") + " · " + esc((sel.style || []).slice(0, 2).join(" · ")) + "</div></span>" +
            '<span class="spacer"></span>' +
            '<button class="btn primary small" data-action="goto-step" data-step="2">用这张进入第 2 步 →</button>' +
          "</div>"
        : "") +
      '<div class="card-body">' +
        (!images.length && job ? "" : comfyWarning(cfg)) +
        (images.length || job
          ? '<div class="img-grid">' + tiles + skeletons + "</div>"
          : '<div class="notice info"><b>还没有场景图</b><span>点右上角「生成场景图」，默认一次 9 张，风格从冷峻到暖调均匀分布。挑一张最接近想象的，再进入第 2 步。</span></div>') +
      "</div>" +
    "</div>" +
    stepMetaLine(p.steps_view.find((v) => v.n === 1) || {})
  );
}

function layoutMapCard() {
  const map = state.project && state.project.layout_map;
  const hasLayout = !!(state.project && state.project.layout &&
    (((state.project.layout.objects) || []).length || ((state.project.layout.shells) || []).length));
  if (!map || !map.file) {
    return (
      '<div class="card"><div class="card-head"><h3>布局示意图</h3>' +
        '<span class="sub">俯视 · 由布局数据直接绘制</span><span class="spacer"></span>' +
        '<button class="btn ghost small" data-action="layout-map">' + (hasLayout ? "生成示意图" : "还没有布局") + "</button></div>" +
      '<div class="card-body"><div class="notice"><b>' +
        (hasLayout ? "布局已就绪，点右侧生成示意图" : "要先有布局才能画示意图") +
        "</b><span>示意图不是 AI 画的，而是按每个对象的坐标和尺寸绘制：色块＝对象，字＝对象名，网格 2 m。" +
        "第 2 步完成后会自动生成一张。</span></div></div></div>"
    );
  }
  return (
    '<div class="card"><div class="card-head"><h3>布局示意图</h3>' +
      '<span class="sub">俯视 · 北向上 · ' + (map.objects || 0) + " 个块面 / " + (map.shells || 0) + " 个外壳</span>" +
      '<span class="spacer"></span>' +
      '<button class="btn ghost small" data-action="layout-map">重新生成</button></div>' +
    '<div class="card-body">' +
      '<div class="preview zoom-thumb" data-action="zoom-image" data-src="' + esc(map.file) + '" data-title="布局示意图" title="点击放大">' +
        '<img src="' + fileUrl(map.file) + '&v=' + Date.now() + '" alt="布局示意图">' +
      "</div>" +
      '<div class="small muted" style="margin-top:6px">这张图由布局数据直接绘制：每个色块是一个块面对象，标注是它的名字，网格 2 m 一格。' +
        "后续摆模型、对位置都以它为准。</div>" +
    "</div></div>"
  );
}

function panel2() {
  const p = state.project;
  const layout = p.layout || {};
  const block = p.blockout || {};
  const objects = layout.objects || [];
  const rows = objects.map((o) => (
    '<div class="list-row">' +
      '<span class="lr-num">' + esc(o.id) + "</span>" +
      '<span class="lr-main"><span class="lr-title">' + esc(o.label) + '<span class="pill idle">' + esc(o.prim) + "</span></span>" +
      '<span class="lr-sub">' + esc((o.detail || "") + " · " + (o.material || "")) + "</span></span>" +
      '<span class="small mono muted">' + (o.size || []).map((v) => Number(v).toFixed(1)).join(" × ") + " m</span>" +
    "</div>"
  )).join("");

  return (
    modelBar(2, "llm", "视觉模型会读当前选中的场景图重建体块；也可以退回本地规则布局") +
    '<div class="card">' +
      '<div class="card-head"><h3>简模预览</h3><span class="sub">Blender 无头渲染 · 白色方块体量</span><span class="spacer"></span>' +
        '<button class="btn ghost small" data-action="open-blender" data-what="blockout">' + icon("open") + " 在 Blender 中打开</button>" +
        '<button class="btn small" data-action="step2-build">' + (block.preview ? "重新搭建" : "开始搭建简模") + "</button>" +
      "</div>" +
      '<div class="card-body">' +
        (block.preview
          ? '<div class="preview"><span class="corner tl"></span><span class="corner tr"></span><span class="corner bl"></span><span class="corner br"></span>' +
            '<img src="' + fileUrl(block.preview) + '" alt="简模预览">' +
            '<div class="pv-bar"><span>' + (block.objects || 0) + " 个块面对象 · " + esc({ llm: "大模型布局", vision: "视觉重建" }[block.source] || "启发式布局") + " · " + fmtTime(block.seconds) + "</span>" +
            '<span class="pv-actions"><button class="btn quiet small" data-action="open-folder" data-path="models/blockout">目录</button></span></div></div>'
          : '<div class="preview"><div class="preview-ph">' + (layout.objects && layout.objects.length ? "已规划 " + layout.objects.length + " 个块面，点右上角「开始搭建简模」" : "还没有简模，先在第 1 步选定场景图") + "</div></div>") +
      "</div>" +
    "</div>" +
    (objects.length
      ? layoutMapCard() + '<div class="card"><div class="card-head"><h3>块面清单</h3><span class="sub">' + objects.length + ' 个对象</span><span class="spacer"></span>' +
        '<button class="btn ghost small" data-action="open-folder" data-path="models/blockout">打开目录</button></div>' +
        '<div class="card-body flush"><div class="list">' + rows + "</div></div></div>"
      : "") +
    stepMetaLine(p.steps_view.find((v) => v.n === 2) || {})
  );
}

const SPECIES_LABEL = {
  cedar: "雪松", fir: "冷杉", pine: "松", broadleaf: "阔叶", shrub: "灌木",
  boulder: "岩石", slab: "板石", pebble: "卵石",
};

function speciesLabel(key) {
  const [kind, species] = String(key || "").split(":");
  return SPECIES_LABEL[species] || (kind === "rock" ? "岩石" : "树");
}

function pickModelFile(id) {
  const input = document.createElement("input");
  input.type = "file";
  input.accept = ".glb,.gltf,.obj,.fbx,.ply,.stl";
  input.style.display = "none";
  document.body.appendChild(input);
  input.addEventListener("change", async () => {
    const file = input.files && input.files[0];
    document.body.removeChild(input);
    if (!file) return;
    if (file.size > 200 * 1024 * 1024) {
      alert("模型文件超过 200 MB");
      return;
    }
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        await api(P("/models/" + encodeURIComponent(id) + "/import"), "POST", {
          name: file.name,
          data: String(reader.result || ""),
        });
        await refresh();
        toast && toast("已导入 " + file.name);
      } catch (err) {
        alert("导入失败：" + (err.message || err));
      }
    };
    reader.readAsDataURL(file);
  });
  input.click();
}

function suggestionFor(id) {
  const items = (state.project && state.project.suggestions) || [];
  return items.find((s) => s.id === id) || null;
}

function cloudNote(suggestion, id, compact) {
  if (!suggestion) return "";
  const why = (suggestion.reasons || []).join("；");
  return (
    '<div class="cloud-note">' +
      '<div class="cloud-flag">' + icon("alert") + " 建议使用更好的模型生成</div>" +
      (why ? '<div class="cloud-why">' + esc(why) + "</div>" : "") +
      '<div class="row" style="margin-top:7px">' +
        '<button class="btn quiet small" data-action="cloud-jump" data-url="' + esc(suggestion.cloud_url) + '">' +
          icon("open") + " 去混元 3D 生成</button>" +
        '<span class="spacer"></span>' +
        '<button class="btn small" data-action="model-import" data-id="' + esc(id) + '">导入生成结果</button>' +
      "</div>" +
    "</div>"
  );
}

function panel3() {
  const p = state.project;
  const objects = (p.layout && p.layout.objects) || [];
  const models = p.models || [];
  const preview = p.models_preview || {};
  const job = activeJob(3);
  const cards = models.map((m) => {
    const note = cloudNote(suggestionFor(m.id), m.id, true);
    const st = m.status === "done" ? "done" : m.status === "error" ? "error" : "idle";
    return (
      '<div class="card" style="border-radius:12px">' +
        (m.preview
          ? '<div class="zoom-thumb" data-action="model-preview" data-id="' + esc(m.id) + '" title="点击放大"><img src="' + fileUrl(m.preview) + '" style="width:100%;aspect-ratio:4/3;object-fit:cover;display:block"><span class="zoom-badge">放大</span></div>'
          : '<div class="preview-ph" style="aspect-ratio:4/3">无预览</div>') +
        '<div class="card-body tight">' +
          '<div class="row"><b style="font-size:12.5px">' + esc(m.label) + "</b><span class=\"spacer\"></span>" + pill(st, st === "done" ? "完成" : "失败") + "</div>" +
          '<div class="small muted" style="margin-top:3px">' + esc(m.id) + " · " + esc(PROVIDER_LABEL[m.provider] || m.provider || "-") + " · " + (m.faces || 0) + " 面</div>" +
          '<div class="row" style="margin-top:8px">' +
            '<button class="btn quiet small" data-action="model-adjust" data-id="' + esc(m.id) + '">' + icon("edit") + " 补充描述</button>" +
            '<span class="spacer"></span>' +
            '<button class="btn small" data-action="model-regen" data-id="' + esc(m.id) + '">' + icon("refresh") + " 重生成</button>" +
          "</div>" +
          (m.prim === "foliage" || m.prim === "rock"
            ? '<div class="row" style="margin-top:6px"><button class="btn quiet small" data-action="model-proto" data-id="' + esc(m.id) + '">用它作为全场原型</button></div>'
            : "") +
          note +
        "</div>" +
      "</div>"
    );
  }).join("");

  const orphanSuggestions = ((p.suggestions || []).filter(
    (s) => !models.find((m) => m.id === s.id)
  ));
  const protos = p.prototypes || {};
  const protoKinds = Object.keys(protos);
  const protoLine = protoKinds.length
    ? '<div class="proto-line">' + protoKinds.map((kind) =>
        '<span class="proto-chip">' + esc(speciesLabel(kind)) + " 原型：" +
        esc(String(protos[kind]).split("/").pop()) +
        '<button class="proto-x" data-action="proto-clear" data-kind="' + esc(kind) + '" title="清除原型">×</button></span>'
      ).join("") + '<span class="small muted">全场同类物体都会复制这个模型</span></div>'
    : "";
  const suggestionCard = (orphanSuggestions.length || protoLine)
    ? '<div class="card" id="suggest-card"><div class="card-head"><h3>建议升级的物体</h3><span class="sub">本地建模只能给近似形体</span><span class="spacer"></span>' +
      '<button class="btn ghost small" data-action="cloud-site">打开混元 3D 广场</button></div>' +
      protoLine +
      (orphanSuggestions.length ? '<div class="card-body"><div class="suggest-list">' +
      orphanSuggestions.map((s) =>
        '<div class="suggest-row"><div><b>' + esc(s.label || s.id) + "</b>" +
        '<div class="small muted">' + esc(s.prim || "") + (s.size ? " · " + esc(s.size) : "") + "</div>" +
        '<div class="small muted">' + esc((s.reasons || []).join("；")) + "</div></div>" +
        "<div>" + '</div><div class="suggest-actions">' +
        '<button class="btn quiet small" data-action="cloud-jump" data-url="' + esc(s.cloud_url) + '">生成</button>' +
        '<button class="btn small" data-action="model-import" data-id="' + esc(s.id) + '">导入</button>' +
        "</div></div>"
      ).join("") + "</div></div>" : "") + "</div>"
    : "";

  const pending = objects.filter((o) => !models.find((m) => m.id === o.id && m.status === "done"));

  return (
    modelBar(3, "model3d", "默认 TRELLIS.2 原生 PBR；也可切 Hunyuan3D 或 Tripo 云端") +
    '<div class="card">' +
      '<div class="card-head"><h3>替换后的场景</h3><span class="sub">' + models.filter((m) => m.status === "done").length + " / " + objects.length + " 个模型已替换</span><span class=\"spacer\"></span>" +
        (preview.blend ? '<button class="btn ghost small" data-action="open-blender" data-what="models">' + icon("open") + " 在 Blender 中打开</button>" : "") +
        '<button class="btn small" data-action="step3-build">' + (models.length ? (pending.length ? "继续替换剩余" : "全部重新替换") : "开始替换模型") + "</button>" +
      "</div>" +
      '<div class="card-body">' +
        (preview.preview
          ? '<div class="preview zoom-thumb" data-action="model-preview-all" title="点击放大"><img src="' + fileUrl(preview.preview) + '" alt="真实模型场景"><div class="pv-bar"><span>融合预览 · ' + (preview.views ? preview.views.length + " 个视角" : "1 个视角") + '</span><span class="pv-actions"><button class="btn quiet small" data-action="open-folder" data-path="models/scene">目录</button></span></div></div>'
          : '<div class="preview"><div class="preview-ph">' + (job ? "正在逐个替换模型…" : "还没有替换后的预览") + "</div></div>") +
      "</div>" +
    "</div>" +
    (models.length
      ? '<div class="card"><div class="card-head"><h3>模型清单</h3><span class="sub">' + (pending.length ? pending.length + " 个待替换" : "全部完成") + "</span><span class=\"spacer\"></span>" +
        '<button class="btn ghost small" data-action="goto-step" data-step="4">下一步：零件 →</button></div>' +
        '<div class="card-body"><div class="img-grid" style="grid-template-columns:repeat(auto-fill,minmax(196px,1fr))">' + cards + "</div></div></div>"
      : "") +
    suggestionCard +
    stepMetaLine(p.steps_view.find((v) => v.n === 3) || {})
  );
}

function panel4() {
  const p = state.project;
  const parts = p.parts || [];
  const view = p.steps_view.find((v) => v.n === 4) || {};
  const done = parts.filter((x) => x.status === "done").length;
  const job = activeJob(4);
  const durations = parts.filter((x) => x.duration).map((x) => x.duration);
  const avg = durations.length ? durations.reduce((a, b) => a + b, 0) / durations.length : 0;

  const rows = parts.map((part) => (
    '<tr>' +
      '<td class="num">' + esc(part.id) + "</td>" +
      '<td><b style="font-weight:600">' + esc(part.name) + "</b><div class=\"desc\">" + esc(part.material || "") + " · " + esc(part.prim || "") + "</div></td>" +
      '<td><div class="desc clamp2">' + esc(part.placement || "") + "</div></td>" +
      '<td>' + pill(part.status === "done" ? "done" : part.status === "error" ? "error" : part.status === "building" ? "running" : "idle", part.status === "done" ? "完成" : part.status === "error" ? "失败" : part.status === "building" ? "建模中" : "待建模") + "</td>" +
      '<td class="num">' + (part.duration ? fmtTime(part.duration) : "—") + "</td>" +
      '<td><div class="row" style="justify-content:flex-end">' +
        '<button class="icon-btn" data-action="part-preview" data-id="' + esc(part.id) + '" title="预览">' + icon("open") + "</button>" +
        '<button class="icon-btn" data-action="part-edit" data-id="' + esc(part.id) + '" title="编辑">' + icon("edit") + "</button>" +
        '<button class="icon-btn" data-action="part-regen" data-id="' + esc(part.id) + '" title="重生成">' + icon("refresh") + "</button>" +
        '<button class="icon-btn" data-action="part-delete" data-id="' + esc(part.id) + '" title="删除">' + icon("trash") + "</button>" +
      "</div></td>" +
    "</tr>"
  )).join("");

  return (
    modelBar(4, "model3d", "批量建模可中断，进度与用时实时统计") +
    '<div class="grid-2" style="grid-template-columns:minmax(0,1fr) 300px">' +
      '<div class="card">' +
        '<div class="card-head"><h3>零件清单</h3><span class="sub">' + parts.length + " 个 · " + done + " 个已建模</span><span class=\"spacer\"></span>" +
          '<button class="btn ' + (parts.length ? "ghost " : "") + 'small" data-action="step4-plan">' + (parts.length ? "让 AI 重新规划清单" : "让 AI 规划零件清单") + "</button>" +
        "</div>" +
        '<div class="card-body flush">' +
          (parts.length
            ? '<table class="tbl tbl-parts"><thead><tr><th style="width:46px">ID</th><th style="width:26%">零件</th><th style="width:34%">放置与用途</th><th style="width:78px">状态</th><th style="width:60px">用时</th><th style="width:120px"></th></tr></thead><tbody>' + rows + "</tbody></table>"
            : '<div class="card-body"><div class="notice"><b>还没有零件清单</b><span>AI 会按场景描述列出用来补充细节的零件，并写明放在哪里、怎么用。用不上的可以手动删除。</span></div></div>') +
        "</div>" +
      "</div>" +
      '<div class="card">' +
        '<div class="card-head"><h3>批量建模</h3><span class="sub">可中断继续</span></div>' +
        '<div class="card-body" style="display:flex;flex-direction:column;gap:12px">' +
          '<div class="row"><span class="mono" style="font-size:20px">' + (job ? job.done : done) + "<span class=\"muted\" style=\"font-size:12px\">/" + (job ? job.total : parts.length) + "</span></span>" +
            '<span class="spacer"></span>' + (job ? pill(job.status === "paused" ? "paused" : "running", job.status === "paused" ? "已暂停" : "进行中") : done === parts.length && parts.length ? pill("done", "全部完成") : pill("idle", "待开始")) + "</div>" +
          '<div class="dock-bar" style="background:#1b2229;border-radius:2px"><i style="width:' + (job ? job.percent : parts.length ? Math.round((done / parts.length) * 100) : 0) + '%"></i></div>' +
          '<div class="kv"><span class="k">平均用时</span><span class="v">' + (avg ? avg.toFixed(1) + "s / 个" : "—") + "</span></div>" +
          '<div class="kv"><span class="k">总用时</span><span class="v">' + (durations.length ? fmtTime(durations.reduce((a, b) => a + b, 0)) : "—") + "</span></div>" +
          '<div class="kv"><span class="k">预计剩余</span><span class="v">' + (job && job.total ? fmtTime(avg * Math.max(0, job.total - job.done)) : "—") + "</span></div>" +
          '<div class="hr"></div>' +
          (done === parts.length && parts.length && !job
            ? '<button class="btn primary wide" data-action="goto-step" data-step="5">进入第 5 步 →</button>' +
              '<button class="btn ghost wide" data-action="step4-build" data-force="1">全部重做</button>'
            : '<button class="btn primary wide" data-action="step4-build">' + (done ? "继续批量建模" : "开始批量建模") + "</button>" +
              (done ? '<button class="btn ghost wide" data-action="step4-build" data-force="1">全部重做</button>' : "")) +
        "</div>" +
      "</div>" +
    "</div>" +
    stepMetaLine(view)
  );
}

function panel5() {
  const p = state.project;
  const parts = (p.parts || []).filter((x) => x.status === "done");
  const placement = p.placement || {};
  const integrated = p.integrated || {};
  const rows = parts.map((part) => {
    const pos = (placement[part.id] && placement[part.id].pos) || [0, 0, 0];
    const rot = (placement[part.id] && placement[part.id].rot) || [0, 0, 0];
    const scale = (placement[part.id] && placement[part.id].scale) || 1;
    const field = (key, value, idx) =>
      '<input class="input" type="number" step="0.1" style="width:64px;padding:4px 6px;font-size:11px" data-action="set-pos" data-id="' + esc(part.id) + '" data-key="pos" data-idx="' + idx + '" value="' + Number(value).toFixed(1) + '">';
    return (
      '<tr>' +
        '<td class="num">' + esc(part.id) + "</td>" +
        '<td><b style="font-weight:600">' + esc(part.name) + "</b>" +
          '<div class="desc">' + esc(part.placement || "") + "</div></td>" +
        "<td><div class=\"row\" style=\"gap:4px\">" + field("pos", pos[0], 0) + field("pos", pos[1], 1) + field("pos", pos[2], 2) + "</div></td>" +
        '<td><input class="input" type="number" step="5" style="width:56px;padding:4px 6px;font-size:11px" data-action="set-yaw" data-id="' + esc(part.id) + '" value="' + Number(rot[2] || 0).toFixed(0) + '"></td>' +
        '<td><input class="input" type="number" step="0.05" min="0.1" style="width:56px;padding:4px 6px;font-size:11px" data-action="set-scale" data-id="' + esc(part.id) + '" value="' + Number(scale).toFixed(2) + '"></td>' +
      "</tr>"
    );
  }).join("");

  return (
    modelBar(5, "llm", "落位可手动微调，融合由 Blender 执行") +
    '<div class="card">' +
      '<div class="card-head"><h3>融合结果</h3><span class="sub">' + (integrated.object_count || 0) + " 个物体 · " + (integrated.missing || []).length + " 个缺失</span><span class=\"spacer\"></span>" +
        (integrated.blend ? '<button class="btn ghost small" data-action="open-blender" data-what="integrate">' + icon("open") + " 在 Blender 中打开</button>" : "") +
        '<button class="btn ' + (integrated.preview ? "" : "primary ") + 'small" data-action="step5-build">' + (integrated.preview ? "重新融合" : "融合场景与零件") + "</button>" +
      "</div>" +
      '<div class="card-body">' +
        (integrated.preview
          ? '<div class="preview"><img src="' + fileUrl(integrated.preview) + '" alt="融合预览">' +
            '<div class="pv-bar"><span>' + (integrated.glb ? "scene.glb · " : "") + (integrated.fbx ? "scene.fbx · " : "") + fmtTime(integrated.seconds) + "</span>" +
            '<span class="pv-actions"><button class="btn quiet small" data-action="open-folder" data-path="integrated">目录</button></span></div></div>' +
            ((integrated.views || []).length > 1
              ? '<div class="thumb-strip" style="margin-top:10px">' + integrated.views.map((v) => '<img src="' + fileUrl(v) + '" alt="视角">').join("") + "</div>"
              : "")
          : '<div class="preview"><div class="preview-ph">还没有融合结果。先确认下面的落位，再点「融合场景与零件」。</div></div>') +
      "</div>" +
    "</div>" +
    (parts.length
      ? '<div class="card"><div class="card-head"><h3>零件落位</h3><span class="sub">改完数字点空白处生效，再点「重新融合」</span></div>' +
        '<div class="card-body flush"><table class="tbl"><thead><tr><th>ID</th><th>零件</th><th>位置 x / y / z (米)</th><th>朝向 °</th><th>缩放</th></tr></thead><tbody>' + rows + "</tbody></table></div></div>"
      : "") +
    stepMetaLine(p.steps_view.find((v) => v.n === 5) || {})
  );
}

const ENGINE_STATUS = { prepared: "工程已生成，待导入", launched: "已提交给 UE，等待脚本执行", imported: "UE 导入完成", import_failed: "UE 导入报错", launch_failed: "UE 启动失败" };

function panel6() {
  const p = state.project;
  const cfg = state.settings.steps["6"];
  const engine = p.engine || {};
  const result = engine.result || null;
  const integrated = p.integrated || {};
  const tod = ["dawn", "noon", "dusk", "night"];
  const todLabel = { dawn: "清晨", noon: "正午", dusk: "黄昏", night: "夜晚" };

  const resultRows = result
    ? (result.steps || []).map((s) => (
        '<div class="list-row"><span class="lr-main"><span class="lr-title">' + esc(s.step) + "</span><span class=\"lr-sub\">" + esc(s.detail || "") + "</span></span>" + pill(s.ok ? "done" : "error", s.ok ? "OK" : "失败") + "</div>"
      )).join("")
    : "";

  if (!integrated.preview) {
    return lockedPanel({ lock_reason: "先完成第 5 步场景融合" });
  }

  return (
    '<div class="card"><div class="card-head"><h3>引擎落地</h3><span class="sub">Unreal Engine 5 · 打光 / 加雾 / 上材质</span><span class="spacer"></span>' +
      '<button class="btn ghost small" data-action="open-ue">UE 工程目录</button>' +
    "</div>" +
    '<div class="card-body">' +
      '<div class="inline-fields">' +
        '<div class="field"><label>工程名（英文）</label><input class="input" data-param="project_name" value="' + esc(cfg.project_name || ((engine.manifest_data || {}).project_name) || "SceneForgeScene") + '"></div>' +
        '<div class="field"><label>时段</label><div class="chip-row">' +
          tod.map((t) => '<button class="chip' + (cfg.time_of_day === t ? " is-on" : "") + '" data-action="set-tod" data-tod="' + t + '">' + todLabel[t] + "</button>").join("") +
        "</div></div>" +
      "</div>" +
      '<div class="inline-fields" style="margin-top:12px">' +
        '<div class="field"><label>平行光强度 · ' + Number(cfg.light_intensity || 3).toFixed(1) + '</label><input class="range" type="range" min="0.2" max="8" step="0.1" data-param="light_intensity" value="' + Number(cfg.light_intensity || 3) + '"></div>' +
        '<div class="field"><label>雾密度 · ' + Number(cfg.fog_density || 0.02).toFixed(3) + '</label><input class="range" type="range" min="0" max="0.12" step="0.002" data-param="fog_density" value="' + Number(cfg.fog_density || 0.02) + '"></div>' +
      "</div>" +
      '<div class="inline-fields" style="margin-top:12px">' +
        '<div class="field"><label>材质粗糙度 · ' + Number(cfg.roughness || 0.6).toFixed(2) + '</label><input class="range" type="range" min="0.1" max="1" step="0.02" data-param="roughness" value="' + Number(cfg.roughness || 0.6) + '"></div>' +
        '<div class="field"><label>雾颜色</label><input class="input" data-param="fog_color" value="' + esc(cfg.fog_color || "#8fa4b3") + '"></div>' +
      "</div>" +
      '<div class="hr"></div>' +
      '<div class="row wrap">' +
        '<button class="btn primary" data-action="step6-build" data-launch="0">生成 UE 工程</button>' +
        '<button class="btn" data-action="step6-build" data-launch="1">' + icon("play") + " 生成并导入 UE</button>" +
        '<span class="spacer"></span>' +
        '<span class="small muted">导入脚本会新建关卡、导入全部网格与贴图、布光、加雾并保存。</span>' +
      "</div>" +
    "</div></div>" +
    '<div class="card"><div class="card-head"><h3>交付体检</h3><span class="sub">商用交付评分 · 缺什么、能不能交</span><span class="spacer"></span>' +
      '<button class="btn ghost small" data-action="run-audit">' + (p.audit ? "重新体检" : "开始体检") + "</button>" +
      '<button class="btn ghost small" data-action="open-report">报告目录</button>' +
    "</div>" +
    '<div class="card-body">' +
      (p.audit
        ? '<div class="audit-head"><span class="audit-score">' + Number(p.audit.score || 0).toFixed(1) + "</span>" +
            '<span class="audit-grade is-' + String(p.audit.grade || "d").toLowerCase() + '">' + esc(p.audit.grade || "-") + " 级</span>" +
            '<span class="audit-sub">' + "资产质量分 · " + (p.audit.commercial_ready ? "达到可交付线" : "未达到可交付线") +
              " · 阻断 " + (Array.isArray(p.audit.blockers) ? p.audit.blockers.length : Number(p.audit.blockers || 0)) +
              " · 提示 " + (Array.isArray(p.audit.warnings) ? p.audit.warnings.length : Number(p.audit.warnings || 0)) + "</span></div>" +
          '<div class="audit-bars">' + (p.audit.dimensions || []).map((d) => {
            const pct = Math.round((100 * Number(d.points || 0)) / Math.max(1, Number(d.weight || 1)));
            return '<div class="audit-bar"><span>' + esc(d.label) + "</span><i><b style=\"width:" + pct + '%"></b></i><em>' + Number(d.points || 0).toFixed(1) + "</em></div>";
          }).join("") + "</div>" +
          ((p.audit.actions || []).length
            ? '<ul class="audit-actions">' + p.audit.actions.map((a) => "<li>" + esc(a) + "</li>").join("") + "</ul>"
            : "")
        : '<div class="notice info"><b>还没有体检</b><span>体检会检查完整度、真实尺度、几何、材质、光照、引擎交付、性能与许可，并给出下一步清单。第 5 步完成后即可体检。</span></div>') +
    "</div></div>" +
    '<div class="card"><div class="card-head"><h3>导入状态</h3><span class="sub">' + esc(ENGINE_STATUS[engine.status] || engine.status || "未开始") + "</span><span class=\"spacer\"></span>" +
      '<button class="btn ghost small" data-action="engine-refresh">刷新结果</button></div>' +
      '<div class="card-body">' +
        (engine.uproject
          ? '<div class="kv"><span class="k">工程文件</span><span class="v">' + esc(engine.uproject) + "</span></div>" +
            '<div class="kv" style="margin-top:6px"><span class="k">导入脚本</span><span class="v">' + esc(engine.script || "") + "</span></div>" +
            '<div class="kv" style="margin-top:6px"><span class="k">对象数量</span><span class="v">' + (engine.objects || 0) + "</span></div>"
          : '<div class="notice info"><b>还没有生成 UE 工程</b><span>点「生成 UE 工程」会写出 .uproject、场景清单和 Python 导入脚本；点「生成并导入 UE」会启动编辑器执行脚本。</span></div>') +
        (resultRows ? '<div class="hr"></div><div class="list">' + resultRows + "</div>" : "") +
        (engine.launch && engine.launch.detail ? '<div class="notice" style="margin-top:10px"><b>启动信息</b><span>' + esc(engine.launch.detail) + "</span></div>" : "") +
      "</div>" +
    "</div>" +
    stepMetaLine(p.steps_view.find((v) => v.n === 6) || {})
  );
}

// --------------------------------------------------------------------- dock
function activeJob(step) {
  const p = state.project;
  if (!p || !p.active_job) return null;
  if (step && p.active_job.step !== step) return null;
  return p.active_job;
}

function renderDock() {
  const host = $("#dock");
  const job = state.project && state.project.active_job;
  if (!job) {
    host.hidden = true;
    host.innerHTML = "";
    return;
  }
  const wasHidden = host.hidden;
  host.hidden = false;
  host.classList.toggle("is-new", wasHidden);
  host.classList.toggle("is-open", state.dockOpen);
  const pct = job.total ? Math.round((job.done / job.total) * 100) : Math.min(96, Math.round((job.elapsed || 0) * 2));
  host.innerHTML =
    '<div class="dock-head">' +
      '<span class="pill running"><i></i>' + (job.status === "paused" ? "已暂停" : "进行中") + "</span>" +
      '<span class="dk-title">' + esc(job.title) + "</span>" +
      '<span class="dk-msg">' + esc(job.message || "") + "</span>" +
      '<span class="dk-pct mono">' + job.done + "/" + (job.total || "?") + " · " + pct + "%</span>" +
      '<button class="icon-btn" data-action="job-pause" title="' + (job.status === "paused" ? "继续" : "暂停") + '">' + (job.status === "paused" ? icon("play") : icon("pause")) + "</button>" +
      '<button class="icon-btn" data-action="job-cancel" title="中断">' + icon("trash") + "</button>" +
      '<button class="icon-btn" data-action="toggle-dock" title="日志">' + icon("chevron") + "</button>" +
    "</div>" +
    '<div class="dock-bar"><i style="width:' + pct + '%"></i></div>' +
    '<div class="dock-log"><pre>' + esc((job.log || []).slice(-60).join("\n")) + "</pre></div>";
}

// ---------------------------------------------------------------- inspector
function renderInspector() {
  const host = $("#inspBody");
  $$("#inspTabs .tab").forEach((t) => t.classList.toggle("is-on", t.dataset.tab === state.tab));
  if (!state.project) {
    host.innerHTML = '<div class="insp-section"><h4>开始</h4><div class="sec-body"><div class="small muted">新建工程后，这里会显示当前步骤的参数和任务记录。</div></div></div>';
    return;
  }
  host.innerHTML = state.tab === "jobs" ? jobsTab() : paramsTab();
  bindInspector();
}

function paramsTab() {
  const p = state.project;
  const view = (p.steps_view || []).find((v) => v.n === state.step) || {};
  const cfg = state.settings.steps[String(state.step)];
  const stepTitle = STEPS.find((s) => s.n === state.step).label;
  const num = (key, label, min, max, step, hint) => (
    '<div class="field"><label>' + esc(label) + '</label><input class="input" type="number" data-step="' + state.step + '" data-param="' + key + '" min="' + min + '" max="' + max + '" step="' + step + '" value="' + Number(cfg[key]) + '">' +
    (hint ? '<span class="hint">' + esc(hint) + "</span>" : "") + "</div>"
  );
  let body = "";
  if (state.step === 1) {
    body += '<div class="field"><label>阶段一 · 批量候选</label><div class="row">' +
      num("candidates", "候选张数", 4, 30, 1, "低分辨率批量探索，只用来挑一张主参考") +
      '<button class="btn small" data-action="run-candidates">生成候选</button></div>' +
      (p.candidate_sheet ? '<a class="thumb-link" href="' + fileUrl(p.candidate_sheet) + '" target="_blank"><img class="shot small" src="' + fileUrl(p.candidate_sheet) + '&v=' + Date.now() + '" alt="候选拼版"></a>' : "") +
      ((p.candidates || []).length ? '<div class="cand-row">' + p.candidates.map((c) =>
        '<span class="cand-wrap"><button class="cand" data-action="adopt-candidate" data-candidate="' + esc(c.id) + '" title="选它作为主参考"><img src="' + fileUrl(c.file) + '" alt="' + esc(c.id) + '"></button>' +
        '<span class="tile-zoom" data-action="zoom-image" data-src="' + esc(c.file) + '" data-title="' + esc("候选 " + c.id) + '" title="放大查看">' + icon("search") + "</span></span>"
      ).join("") + "</div>" : "") +
      '<span class="hint">挑中哪张点它就定为主参考，进入阶段二</span></div>';
    const heroSel = p.selected_image;
    body += '<div class="field"><label>阶段二 · 多视图（基于已选主参考）</label>' +
      (heroSel && heroSel.file
        ? '<div class="hero-pick"><img src="' + fileUrl(heroSel.file) + '&v=' + Date.now() + '" alt="主参考">' +
            '<div class="hero-meta"><b>' + esc(heroSel.id || "主参考") + "</b>" +
            '<span class="small muted">从这里推出 正面 / 侧面 / 背面 / 俯视 / 斜侧</span>' +
            '<button class="btn small" data-action="run-views">' + ((p.views || []).length ? "重新生成全部视角" : "生成多视图") + "</button></div></div>"
        : '<span class="hint">先在下面候选里点一张，或在上面对话区选一张场景图，它就成为主参考</span>') +
      '<div class="row" style="margin-top:6px"></div>' +
      ((p.views || []).length ? '<div class="view-row">' + p.views.map((v) =>
        '<div class="view-card"><img src="' + fileUrl(v.file) + '&v=' + Date.now() + '" alt="' + esc(v.label) + '" data-action="zoom-image" data-src="' + esc(v.file) + '" data-title="' + esc("视角 · " + v.label) + '" style="cursor:zoom-in"><span>' + esc(v.label) + '</span>' +
        '<button class="btn small ghost" data-action="rerun-view" data-view="' + esc(v.label) + '">重跑</button></div>'
      ).join("") + "</div>" : '<span class="hint">正面 / 侧面 / 背面 / 俯瞰 / 斜侧，全部由主参考图推出来；哪个视角崩了只重跑那个</span>') +
      "</div>";
    body += '<div class="stage-sep"><span>阶段一参数（只影响候选与风格图，不影响阶段二多视图）</span></div>';
    body += num("count", "风格图张数", 1, 24, 1, "按风格扩散另外出几张，可与候选并存");
    body += '<div class="field"><label>比例</label><div class="chip-row">' + STYLE_RATIOS.map((r) => '<button class="chip' + (cfg.ratio === r ? " is-on" : "") + '" data-action="set-ratio" data-ratio="' + r + '">' + r + "</button>").join("") + "</div></div>";
    body += '<div class="field"><label>风格扩散 · ' + Number(cfg.style_spread).toFixed(2) + '</label><input class="range" type="range" min="0" max="1" step="0.05" data-step="1" data-param="style_spread" value="' + Number(cfg.style_spread) + '"><span class="hint">0 = 九张几乎一样，1 = 从冷峻到暖调拉开</span></div>';
    body += num("steps", "采样步数", 8, 60, 1);
    body += '<div class="field"><label>补充描述（可选）</label><textarea class="textarea" data-step="1" data-param="extra_prompt" placeholder="例如：加入薄雾、增加断裂石桥">' + esc(cfg.extra_prompt || "") + "</textarea></div>";
  } else if (state.step === 2) {
    body += num("object_limit", "块面数量上限", 4, 24, 1, "对象越多越细，搭建越慢");
    body += '<label class="check"><input type="checkbox" data-step="2" data-param="multi_view" ' + (cfg.multi_view !== false ? "checked" : "") + "> 多视图辅助（顶视布局 + 正立面，额外 ~1 分钟）</label>";
    body += '<label class="check"><input type="checkbox" data-step="2" data-param="controlnet" ' + (cfg.controlnet !== false ? "checked" : "") + "> 用主图结构约束辅助视图（ControlNet）</label>";
    body += '<label class="check"><input type="checkbox" data-step="2" data-param="exterior_only" ' + (cfg.exterior_only !== false ? "checked" : "") + "> 只保留外部体量（跳过室内家具，做室外场景时建议开）</label>";
    body += '<label class="check"><input type="checkbox" data-step="2" data-param="layout_selfcheck" ' + (cfg.layout_selfcheck !== false ? "checked" : "") + "> 布局自检（把俯视示意图回传给视觉模型，修正重叠/悬空，约多 20 秒）</label>";
    const ups = (state.project && state.project.aux_uploads) || [];
    body += '<div class="field"><label>自有参考图（平面图 / 立面图）</label><input class="input" type="file" accept="image/*" data-action="upload-aux"><span class="hint">上传后会和主图一起交给视觉模型，并标注“位置与尺寸以此为准”</span>';
    if (ups.length) {
      body += '<div class="small muted" style="margin-top:6px">' + ups.map((u) =>
        esc(u.label) + " · " + esc(u.name) + ' <button class="btn small ghost" data-action="del-aux" data-file="' + esc(u.file) + '">移除</button>'
      ).join("<br>") + "</div>";
    }
    body += "</div>";
    body += '<div class="field"><label>补充描述（可选）</label><textarea class="textarea" data-step="2" data-param="extra_prompt" placeholder="例如：主路在中间偏左，两侧要有树">' + esc(cfg.extra_prompt || "") + "</textarea></div>";
  } else if (state.step === 3) {
    body += num("faces", "目标面数", 200, 40000, 100, "3d-pipeline 重拓扑会压到这个量级");
    body += '<label class="check"><input type="checkbox" data-step="3" data-param="use_texture" ' + (cfg.use_texture ? "checked" : "") + "> 生成并使用纹理材质</label>";
    body += '<label class="check"><input type="checkbox" data-step="3" data-param="use_pipeline" ' + (cfg.use_pipeline ? "checked" : "") + "> 通过 3d-pipeline 重拓扑与 UV 展开</label>";
  } else if (state.step === 4) {
    body += num("limit", "零件数量上限", 2, 30, 1);
    body += num("faces", "单个零件面数", 200, 20000, 100);
    body += '<label class="check"><input type="checkbox" data-step="4" data-param="use_texture" ' + (cfg.use_texture ? "checked" : "") + "> 使用纹理材质</label>";
  } else if (state.step === 5) {
    body += '<div class="field"><label>材质贴图方案</label><div class="chip-row">' +
      [["procedural", "程序化噪声"], ["sdxl", "SDXL 生成 PBR"], ["projection", "参考图投影"]].map(([k, label]) =>
        '<button class="chip' + ((cfg.texture_scheme || "procedural") === k ? " is-on" : "") + '" data-action="set-texture-scheme" data-scheme="' + k + '">' + label + "</button>"
      ).join("") + '</div><div class="row"><button class="btn small" data-action="build-textures">生成贴图</button><span class="hint">SDXL 方案会用提示词生成无缝 PBR 贴图，覆盖 textures/ 下的占位纹理</span></div></div>';
    body += '<div class="small muted">落位由锚点对象 + 偏移计算出来，可以在场景面板里逐项微调；重新融合会把当前落位写进 .blend/.glb/.fbx。</div>';
    body += '<div class="kv"><span class="k">已建模零件</span><span class="v">' + (p.parts || []).filter((x) => x.status === "done").length + "</span></div>";
    body += '<div class="kv"><span class="k">融合物体</span><span class="v">' + ((p.integrated || {}).object_count || 0) + "</span></div>";
  } else if (state.step === 6) {
    body += '<div class="small muted">灯光、雾和材质的数值在第 6 步场景面板里调整；这里可以指定 UE 编辑器路径。</div>';
    body += '<div class="field"><label>UE 编辑器</label><input class="input" data-env="ue_editor" value="' + esc(state.settings.env.ue_editor) + '"></div>';
  }

  return (
    '<div class="insp-section"><h4>' + esc(stepTitle) + '<span class="spacer"></span>' + pill(view.status) + "</h4>" +
      '<div class="sec-body">' +
        (view.summary ? '<div class="small">' + esc(view.summary) + "</div>" : '<div class="small muted">这一步还没有产出。</div>') +
        (view.error ? '<div class="notice" style="font-size:11.5px">' + esc(String(view.error).slice(0, 260)) + "</div>" : "") +
        '<div class="kv"><span class="k">最近更新</span><span class="v">' + fmtAgo(view.updated_at) + "</span></div>" +
        (view.stale_from ? '<div class="kv"><span class="k">需重做</span><span class="v">第 ' + view.stale_from + " 步改动了</span></div>" : "") +
        '<div class="row" style="margin-top:2px"><button class="btn ghost small" data-action="open-folder" data-path=".">工程目录</button>' +
          '<span class="spacer"></span><button class="btn danger small" data-action="reset-step" data-step="' + state.step + '">重置本步</button></div>' +
      "</div></div>" +
    '<div class="insp-section"><h4>参数</h4><div class="sec-body">' + (body || '<div class="small muted">本步没有额外参数。</div>') + "</div></div>" +
    '<div class="insp-section"><h4>工程</h4><div class="sec-body">' +
      '<div class="field"><label>名称</label><input class="input" data-project-field="name" value="' + esc(p.name) + '"></div>' +
      '<div class="field"><label>场景描述</label><textarea class="textarea" data-project-field="description" rows="4">' + esc(p.description) + "</textarea>" +
      '<span class="hint">改描述会让后续步骤标记为待更新</span></div>' +
      '<div class="kv"><span class="k">工程 ID</span><span class="v">' + esc(p.id) + "</span></div>" +
      '<div class="kv"><span class="k">创建时间</span><span class="v">' + fmtAgo(p.created_at) + "</span></div>" +
      '<div class="hr"></div>' +
      '<button class="btn danger wide" data-action="delete-project" data-pid="' + esc(p.id) + '">' + icon("trash") + " 删除本地工程</button>" +
      '<div class="small muted" style="font-size:11px">连同场景图、模型、零件、融合结果和备份一起删除，不可恢复。</div>' +
    "</div></div>"
  );
}

function jobsTab() {
  const jobs = (state.project.jobs || []).slice().reverse();
  if (!jobs.length) return '<div class="insp-section"><h4>任务</h4><div class="sec-body"><div class="small muted">还没有任务记录。</div></div></div>';
  const rows = jobs.map((j) => (
    '<div class="job-row">' +
      '<span class="job-name">' + esc(j.title) +
        '<div class="small muted">' + esc(fmtAgo(j.started_at)) + " · " + fmtTime(j.elapsed) + (j.total ? " · " + j.done + "/" + j.total : "") + "</div>" +
      "</span>" +
      pill(j.status, j.status === "done" ? "完成" : j.status === "running" ? "进行中" : j.status === "error" ? "失败" : j.status) +
    "</div>"
  )).join("");
  return '<div class="insp-section"><h4>任务记录<span class="spacer"></span><span class="small muted">' + jobs.length + '</span></h4><div class="sec-body" style="gap:0">' + rows + "</div></div>";
}

function bindInspector() {
  $$("#inspBody [data-param][data-step]").forEach((el) => {
    const handler = () => {
      const step = el.dataset.step;
      const key = el.dataset.param;
      let value = el.type === "checkbox" ? el.checked : el.value;
      if (el.type === "number" || el.type === "range") value = Number(value);
      state.settings.steps[step][key] = value;
      saveSettings();
      if (el.type === "range") {
        const label = el.closest(".field").querySelector("label");
        if (label && key === "style_spread") label.textContent = "风格扩散 · " + Number(value).toFixed(2);
      }
    };
    el.addEventListener("change", handler);
    if (el.type === "range") el.addEventListener("input", handler);
  });
  $$("#inspBody [data-project-field]").forEach((el) => {
    el.addEventListener("change", async () => {
      const body = {};
      body[el.dataset.projectField] = el.value;
      try {
        state.project = await api(P(""), "PATCH", body);
        toast("工程已更新");
        renderAll();
      } catch (err) { toast("更新失败", String(err.message || err), "err"); }
    });
  });
  $$("#inspBody [data-env]").forEach((el) => {
    el.addEventListener("change", () => {
      state.settings.env[el.dataset.env] = el.value;
      saveSettings();
    });
  });
}

async function saveSettings() {
  try {
    const res = await api("/api/settings", "PUT", { settings: state.settings });
    state.settings = res.settings;
    applyTheme();
  } catch (err) {
    toast("参数保存失败", String(err.message || err), "err");
  }
}

// ------------------------------------------------------------------- actions
document.addEventListener("click", async (ev) => {
  const tabEl = ev.target.closest("#inspTabs .tab");
  if (tabEl) {
    state.tab = tabEl.dataset.tab;
    renderInspector();
    return;
  }
  const el = ev.target.closest("[data-action]");
  if (!el) return;
  const action = el.dataset.action;
  try {
    switch (action) {
      case "open-project":
        await openProject(el.dataset.pid);
        break;
      case "delete-project": {
        const pid = el.dataset.pid;
        const del = state.projects.find((x) => x.id === pid) ||
          (state.project && state.project.id === pid ? { id: pid, name: state.project.name } : null);
        if (!del) break;
        if (!confirm("删除工程「" + del.name + "」？工程文件夹和全部产出都会被删除，无法恢复。")) break;
        await api("/api/projects/" + encodeURIComponent(del.id), "DELETE");
        state.projects = state.projects.filter((x) => x.id !== del.id);
        if (state.project && state.project.id === del.id) {
          state.project = null;
          state.sig = "";
          state.inspSig = "";
        }
        toast("工程已删除", del.name);
        await refreshProjects();
        renderAll(true);
        break;
      }
      case "goto-step":
        state.step = Number(el.dataset.step);
        renderAll();
        break;
      case "new-project":
        openNewProject(null);
        break;
      case "set-provider": {
        const step = el.dataset.step;
        state.settings.steps[step].provider = el.value;
        state.settings.steps[step].model = "";
        await saveSettings();
        renderAll();
        break;
      }
      case "set-model": {
        state.settings.steps[el.dataset.step].model = el.value;
        await saveSettings();
        break;
      }
      case "set-ratio":
        state.settings.steps["1"].ratio = el.dataset.ratio;
        await saveSettings();
        renderAll();
        break;
      case "set-tod":
        state.settings.steps["6"].time_of_day = el.dataset.tod;
        await saveSettings();
        renderAll();
        break;
      case "gen-images":
        await startJob(P("/step1/generate"), { params: { ...state.settings.steps["1"], force: el.dataset.force === "1" } }, "开始生成场景图");
        break;
      case "select-image":
        state.project = await api(P("/step1/select"), "POST", { image_id: el.dataset.img });
        toast("已选用这张场景图");
        renderAll();
        break;
      case "run-candidates":
        await startJob(P("/step1/candidates"),
          { params: { count: Number(state.settings.steps["1"].candidates) || 12, force: true } },
          "批量生成候选参考图");
        break;
      case "adopt-candidate": {
        state.project = await api(P("/step1/adopt"), "POST", { candidate_id: el.dataset.candidate });
        toast("已锁定主参考", "接下来可以生成多视图");
        renderAll();
        break;
      }
      case "run-views":
        await startJob(P("/step1/views"), { params: { ...state.settings.steps["1"] } }, "生成多视图");
        break;
      case "rerun-view":
        await startJob(P("/step1/views"), { params: { ...state.settings.steps["1"], views: [el.dataset.view] } },
          "重跑视角：" + el.dataset.view);
        break;
      case "layout-map": {
        const res = await api(P("/layout-map"), "POST", {});
        if (res.ok) {
          state.project.layout_map = res.layout_map;
          toast("布局示意图已更新");
          renderAll();
        } else {
          toast("生成失败", res.detail, "err");
        }
        break;
      }
      case "step2-build":
        await startJob(P("/step2/build"), { params: { ...state.settings.steps["2"] } }, "开始搭建简模");
        break;
      case "cloud-jump": {
        const url = el.dataset.url || "https://3d.hunyuan.tencent.com/creation";
        window.open(url, "_blank", "noopener");
        toast && toast("已在新标签页打开混元 3D 生成（每天 5 次免费）");
        break;
      }
      case "cloud-site":
        window.open("https://3d.hunyuan.tencent.com/creation", "_blank", "noopener");
        break;
      case "model-import":
        pickModelFile(el.dataset.id);
        break;
      case "model-proto":
        try {
          const res = await api(P("/models/" + el.dataset.id + "/prototype"), "POST", {});
          await refresh();
          toast && toast("已设为原型：" + (res.bucket || ""));
        } catch (err) {
          alert("设置失败：" + (err.message || err));
        }
        break;
      case "proto-clear":
        await api(P("/prototypes"), "POST", { kind: el.dataset.kind, clear: true });
        await refresh();
        toast && toast("已清除原型");
        break;
      case "step3-build":
        await startJob(P("/step3/build"), { params: { ...state.settings.steps["3"] } }, "开始替换模型");
        break;
      case "model-regen":
        await startJob(P("/models/" + el.dataset.id + "/regenerate"), { params: { ...state.settings.steps["3"] } }, "重生成模型");
        break;
      case "model-adjust":
        openModelAdjust(el.dataset.id);
        break;
      case "step4-plan":
        await startJob(P("/step4/plan"), { params: { ...state.settings.steps["4"] } }, "规划零件清单");
        break;
      case "step4-build":
        await startJob(P("/step4/build"), { params: { ...state.settings.steps["4"], force: el.dataset.force === "1" } }, "批量建模");
        break;
      case "part-regen":
        await startJob(P("/parts/" + el.dataset.id + "/regenerate"), { params: { ...state.settings.steps["4"] } }, "重生成零件");
        break;
      case "part-delete": {
        const res = await api(P("/parts/" + el.dataset.id), "DELETE");
        state.project.parts = res.parts;
        toast("已删除零件");
        renderAll();
        break;
      }
      case "part-edit":
        openPartEdit(el.dataset.id);
        break;
      case "zoom-image": {
        const src = el.dataset.src;
        if (!src) break;
        showImageModal(el.dataset.title || "预览", src);
        break;
      }
      case "model-preview": {
        const model = (state.project.models || []).find((x) => x.id === el.dataset.id);
        if (!model || !model.preview) { toast("还没有预览图", "先生成这个模型"); break; }
        showImageModal(model.label || model.id, model.preview,
          [model.id, PROVIDER_LABEL[model.provider] || model.provider || "-", (model.faces || 0) + " 面"].join(" · "));
        break;
      }
      case "model-preview-all": {
        const pv = state.project.models_preview || {};
        if (!pv.preview) break;
        showImageModal("替换后的场景", pv.preview, (state.project.models || []).filter((m) => m.status === "done").length + " 个模型");
        break;
      }
      case "part-preview": {
        const part = (state.project.parts || []).find((x) => x.id === el.dataset.id);
        if (part && part.preview) {
          showImageModal(part.name, part.preview,
            [part.id, part.material, Array.isArray(part.size) ? part.size.map((v) => Number(v).toFixed(2) + "m").join(" × ") : ""]
              .filter(Boolean).join(" · "));
        }
        else toast("这个零件还没有预览图", "先建模再看预览");
        break;
      }
      case "step5-build":
        await startJob(P("/step5/build"), { params: {} }, "融合场景与零件");
        break;
      case "auto-run": {
        if (!confirm("一键成片会按本机显存自动选档，依次跑完六步并生成交付体检。已有成果会复用，模型生成可能需要 10–60 分钟。继续？")) break;
        await startJob(P("/auto"), { params: {} }, "一键成片");
        break;
      }
      case "run-audit": {
        try {
          const res = await api(P("/audit"), "POST", {});
          state.project.audit = res.audit;
          toast("交付体检完成", Number(res.audit.score).toFixed(1) + " 分 · " + res.audit.grade + " 级");
          renderAll(true);
        } catch (err) {
          toast("体检失败", err.message || String(err), "err");
        }
        break;
      }
      case "open-report": {
        const res = await api(P("/open-folder"), "POST", { path: "integrated" });
        if (!res.ok) toast("打开失败", res.detail, "err");
        break;
      }
      case "step6-build": {
        const launch = el.dataset.launch === "1";
        if (launch && !confirm("会启动 Unreal Editor，并在工程里新建 /Game/SceneForge 关卡、导入网格和贴图。首次打开需要编译着色器，可能几分钟。继续？")) break;
        await startJob(P("/step6/build"), { params: { ...state.settings.steps["6"], launch } },
          launch ? "生成并导入 UE" : "生成 UE 工程");
        break;
      }
      case "engine-refresh": {
        const res = await api(P("/engine/refresh"), "POST", {});
        state.project.engine = res.engine;
        toast("已刷新导入结果");
        renderAll();
        break;
      }
      case "open-blender": {
        const res = await api(P("/open"), "POST", { what: el.dataset.what });
        toast("已用 Blender 打开", res.opened);
        break;
      }
      case "open-ue": {
        const res = await api(P("/open-ue"), "POST", {});
        if (!res.ok) toast("打开失败", res.detail, "err");
        break;
      }
      case "open-folder": {
        const path = el.dataset.path || ".";
        const res = /^[A-Za-z]:[\\/]/.test(path)
          ? await api("/api/open-path", "POST", { path })
          : await api(P("/open-folder"), "POST", { path });
        if (!res.ok) toast("打开失败", res.detail, "err");
        break;
      }
      case "job-pause": {
        const job = state.project.active_job;
        if (job) await api("/api/jobs/" + job.id + (job.status === "paused" ? "/resume" : "/pause"), "POST", {});
        break;
      }
      case "job-cancel": {
        const job = state.project.active_job;
        if (job) await api("/api/jobs/" + job.id + "/cancel", "POST", {});
        break;
      }
      case "toggle-dock":
        state.dockOpen = !state.dockOpen;
        renderDock();
        break;
      case "reset-step": {
        if (!confirm("重置这一步会清掉它的产出，确定吗？")) break;
        state.project = await api(P("/reset/" + el.dataset.step), "POST", {});
        toast("已重置第 " + el.dataset.step + " 步");
        renderAll();
        break;
      }
      case "set-mode":
      case "set-accent":
      case "set-text": {
        const patch = action === "set-mode" ? { mode: el.dataset.setMode }
          : action === "set-accent" ? { accent: el.dataset.setAccent }
          : { text: el.dataset.setText };
        setAppearance(patch);
        applyTheme();
        await saveSettings();
        openSettings();
        break;
      }
      case "start-comfy": {
        const res = await api("/api/env/launch-comfy", "POST", {});
        toast(res.ok ? "已请求启动 ComfyUI" : "启动失败", res.detail, res.ok ? "ok" : "err");
        if (res.ok) setTimeout(detectEnv, 4000);
        break;
      }
      case "open-settings":
        openSettings();
        break;
      case "starter":
        openNewProject(BRIEFS[Number(el.dataset.idx)]);
        break;
      default:
        break;
    }
  } catch (err) {
    toast("操作失败", String(err.message || err), "err");
  }
});

// placement numeric edits
document.addEventListener("change", async (ev) => {
  const el = ev.target;
  if (!el.dataset || !el.dataset.action) return;
  if (!["set-pos", "set-yaw", "set-scale"].includes(el.dataset.action)) return;
  const pid = el.dataset.id;
  const body = {};
  if (el.dataset.action === "set-pos") {
    const inputs = $$('input[data-action="set-pos"][data-id="' + pid + '"]');
    body.pos = inputs.map((i) => Number(i.value));
  } else if (el.dataset.action === "set-yaw") {
    const cur = (state.project.placement[pid] && state.project.placement[pid].rot) || [0, 0, 0];
    body.rot = [cur[0] || 0, cur[1] || 0, Number(el.value)];
  } else {
    body.scale = Number(el.value);
  }
  try {
    const res = await api(P("/placement/" + pid), "PATCH", body);
    state.project.placement[pid] = res.placement;
    toast("落位已更新", "记得重新融合");
  } catch (err) { toast("更新失败", String(err.message || err), "err"); }
});

// step 6 sliders live label + persist
document.addEventListener("input", (ev) => {
  const el = ev.target;
  if (!el.dataset || !el.dataset.param || el.type !== "range" || el.dataset.step) return;
  const label = el.closest(".field") && el.closest(".field").querySelector("label");
  const names = { light_intensity: "平行光强度", fog_density: "雾密度", roughness: "材质粗糙度" };
  const fmt = { light_intensity: (v) => Number(v).toFixed(1), fog_density: (v) => Number(v).toFixed(3), roughness: (v) => Number(v).toFixed(2) };
  if (label) label.textContent = (names[el.dataset.param] || el.dataset.param) + " · " + (fmt[el.dataset.param] || String)(el.value);
});
document.addEventListener("change", (ev) => {
  const el = ev.target;
  if (!el.dataset || !el.dataset.param || el.dataset.step) return;
  if (el.type !== "range" && !el.classList.contains("input")) return;
  state.settings.steps["6"][el.dataset.param] = el.type === "range" ? Number(el.value) : el.value;
  saveSettings();
});

async function startJob(path, body, label) {
  const res = await api(path, "POST", body);
  state.project.active_job = res.job;
  state.step = res.job.step;
  state.dockOpen = false;
  toast(label, "任务在后台运行，可随时暂停");
  renderAll();
}

// --------------------------------------------------------------------- modals
function modal(html) {
  const root = $("#modalRoot");
  root.hidden = false;
  root.innerHTML = html;
  root.onclick = (e) => { if (e.target === root) closeModal(); };
  $$("[data-close]", root).forEach((b) => b.addEventListener("click", closeModal));
  return root;
}

function closeModal() {
  const root = $("#modalRoot");
  root.hidden = true;
  root.innerHTML = "";
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeModal();
});

function openNewProject(brief) {
  modal(
    '<div class="sheet small">' +
      '<div class="sheet-head"><h2>新建工程</h2><span class="sub">工程写入本地 projects 目录</span><span class="spacer"></span>' +
        '<button class="icon-btn" data-close>✕</button></div>' +
      '<div class="sheet-body">' +
        '<div class="field"><label>工程名称</label><input class="input" id="npName" placeholder="例如：雾隐林间遗迹" value="' + esc(brief ? brief.name : "") + '"></div>' +
        '<div class="field"><label>场景描述</label><textarea class="textarea" id="npDesc" rows="5" placeholder="描述场景：地点、主体、氛围、光线、散落的物件…">' + esc(brief ? brief.description : "") + "</textarea>" +
        '<span class="hint">描述越具体，布局、零件和材质越贴切；之后也可以直接改。</span></div>' +
      "</div>" +
      '<div class="sheet-foot"><span class="small muted">第 1 步会用这份描述生成场景图</span><span class="spacer"></span>' +
        '<button class="btn ghost" data-close>取消</button><button class="btn primary" id="npCreate">创建工程</button></div>' +
    "</div>"
  );
  $("#npCreate").addEventListener("click", async () => {
    const name = $("#npName").value.trim();
    const description = $("#npDesc").value.trim();
    if (!description) { toast("先写一下场景描述"); return; }
    try {
      const project = await api("/api/projects", "POST", { name, description });
      closeModal();
      state.project = project;
      state.step = 1;
      await refreshProjects();
      renderAll();
      toast("工程已创建", project.id);
    } catch (err) { toast("创建失败", String(err.message || err), "err"); }
  });
}

function openModelAdjust(modelId) {
  const model = (state.project.models || []).find((m) => m.id === modelId) || {};
  const obj = ((state.project.layout || {}).objects || []).find((o) => o.id === modelId) || {};
  modal(
    '<div class="sheet small">' +
      '<div class="sheet-head"><h2>补充描述 · ' + esc(model.label || modelId) + '</h2><span class="spacer"></span><button class="icon-btn" data-close>✕</button></div>' +
      '<div class="sheet-body">' +
        '<div class="small muted">当前体量：' + esc(obj.label || "") + " · " + esc(obj.prim || "") + " · " + (obj.size || []).map((v) => Number(v).toFixed(1)).join(" × ") + " m</div>" +
        '<div class="field"><label>补充描述</label><textarea class="textarea" id="mdDesc" rows="4" placeholder="例如：墙体顶部参差断裂，表面有青苔和裂缝">' + esc(obj.user_desc || model.desc || "") + "</textarea></div>" +
      "</div>" +
      '<div class="sheet-foot"><button class="btn ghost" data-close>取消</button><span class="spacer"></span>' +
        '<button class="btn" id="mdSave">仅保存描述</button><button class="btn primary" id="mdRegen">保存并重生成</button></div>' +
    "</div>"
  );
  $("#mdSave").addEventListener("click", async () => {
    const desc = $("#mdDesc").value.trim();
    try {
      await api(P("/models/" + modelId + "/update"), "POST", { user_desc: desc });
      const obj2 = ((state.project.layout || {}).objects || []).find((o) => o.id === modelId);
      if (obj2) obj2.user_desc = desc;
      closeModal();
      toast("描述已保存");
    } catch (err) { toast("保存失败", String(err.message || err), "err"); }
  });
  $("#mdRegen").addEventListener("click", async () => {
    const desc = $("#mdDesc").value.trim();
    closeModal();
    try {
      await startJob(P("/models/" + modelId + "/regenerate"), { params: { ...state.settings.steps["3"], description: desc } }, "重生成模型");
    } catch (err) { toast("重生成失败", String(err.message || err), "err"); }
  });
}

function openPartEdit(partId) {
  const part = (state.project.parts || []).find((x) => x.id === partId);
  if (!part) return;
  modal(
    '<div class="sheet small">' +
      '<div class="sheet-head"><h2>编辑零件 · ' + esc(part.name) + '</h2><span class="spacer"></span><button class="icon-btn" data-close>✕</button></div>' +
      '<div class="sheet-body">' +
        '<div class="inline-fields">' +
          '<div class="field"><label>名称</label><input class="input" id="peName" value="' + esc(part.name) + '"></div>' +
          '<div class="field"><label>材质</label><select class="select" id="peMat">' +
            ["stone", "moss", "wood", "metal", "plaster", "sand", "foliage", "tile"].map((m) => '<option' + (part.material === m ? " selected" : "") + ">" + m + "</option>").join("") +
          "</select></div>" +
        "</div>" +
        '<div class="field"><label>放置与用途</label><textarea class="textarea" id="pePlace" rows="3">' + esc(part.placement || "") + "</textarea></div>" +
        '<div class="field"><label>生成描述</label><textarea class="textarea" id="pePrompt" rows="3">' + esc(part.prompt || "") + "</textarea></div>" +
      "</div>" +
      '<div class="sheet-foot"><button class="btn ghost" data-close>取消</button><span class="spacer"></span><button class="btn primary" id="peSave">保存</button></div>' +
    "</div>"
  );
  $("#peSave").addEventListener("click", async () => {
    try {
      const res = await api(P("/parts/" + partId), "PATCH", {
        name: $("#peName").value.trim(),
        material: $("#peMat").value,
        placement: $("#pePlace").value.trim(),
        prompt: $("#pePrompt").value.trim(),
      });
      const idx = (state.project.parts || []).findIndex((x) => x.id === partId);
      if (idx >= 0) state.project.parts[idx] = res.part;
      closeModal();
      toast("零件已更新");
      renderAll();
    } catch (err) { toast("保存失败", String(err.message || err), "err"); }
  });
}

function showImageModal(title, rel, meta) {
  modal(
    '<div class="sheet" style="width:min(1400px,100%)">' +
      '<div class="sheet-head"><h2>' + esc(title) + "</h2>" +
        (meta ? '<span class="small muted" style="margin-left:10px">' + esc(meta) + "</span>" : "") +
        '<span class="spacer"></span><span class="small muted" style="margin-right:10px">点击图片放大 · 滚轮缩放 · Esc 关闭</span>' +
        '<button class="icon-btn" data-close>✕</button></div>' +
      '<div class="sheet-body" style="padding:12px">' +
        '<div class="zoom-stage"><img class="zoom-img" src="' + fileUrl(rel) + '" alt="' + esc(title) + '"></div>' +
      "</div>" +
    "</div>"
  );
  const stage = document.querySelector(".zoom-stage");
  const img = stage && stage.querySelector(".zoom-img");
  if (!stage || !img) return;
  let scale = 1;
  const apply = (next, px, py) => {
    scale = Math.max(1, Math.min(8, next));
    img.style.transform = "scale(" + scale + ")";
    img.style.transformOrigin = (px == null ? 50 : px) + "% " + (py == null ? 50 : py) + "%";
    img.style.cursor = scale > 1 ? "zoom-out" : "zoom-in";
    stage.style.cursor = scale > 1 ? "zoom-out" : "zoom-in";
  };
  apply(1);
  // wheel is the primary control: zoom around the pointer, never scroll the page
  stage.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const r = img.getBoundingClientRect();
    const px = Math.max(0, Math.min(100, ((ev.clientX - r.left) / r.width) * 100));
    const py = Math.max(0, Math.min(100, ((ev.clientY - r.top) / r.height) * 100));
    apply(scale * (ev.deltaY < 0 ? 1.2 : 1 / 1.2), px, py);
  }, { passive: false });
  img.addEventListener("dblclick", (ev) => {
    ev.preventDefault();
    if (scale > 1) { apply(1); return; }
    const r = img.getBoundingClientRect();
    apply(2.5, ((ev.clientX - r.left) / r.width) * 100, ((ev.clientY - r.top) / r.height) * 100);
  });
  const onKey = (ev) => {
    if (ev.key === "Escape") { document.removeEventListener("keydown", onKey); }
  };
  document.addEventListener("keydown", onKey);
}

// ------------------------------------------------------------------- settings
function envMap() {
  const map = {};
  (state.env || []).forEach((e) => { map[e.key] = e; });
  return map;
}

function envStatusPill(entry) {
  if (!entry) return '<span class="pill idle"><i></i>未检测</span>';
  const label = entry.status === "ok" ? "可用" : entry.status === "warn" ? "需注意" : "未就绪";
  const cls = entry.status === "ok" ? "done" : entry.status === "warn" ? "stale" : "idle";
  return '<span class="pill ' + cls + '"><i></i>' + label + "</span>";
}

function renderEnv() {
  const env = envMap();
  const keys = [["blender", "Blender"], ["comfy", "ComfyUI"], ["ollama", "Ollama"], ["ue", "UE5"], ["hunyuan", "Hunyuan3D"], ["trellis", "TRELLIS.2"], ["tripo", "Tripo"]];
  const dots = keys.map(([k, label]) => {
    const e = env[k];
    const cls = e ? e.status : "off";
    return '<span class="env-dot ' + cls + '" title="' + esc((e && e.detail) || "未检测") + '"><i></i>' + label + "</span>";
  }).join("");
  const inline = $("#envInline");
  if (inline) inline.innerHTML = dots;
  const rail = $("#railEnv");
  if (rail) {
    rail.innerHTML = keys.slice(0, 4).map(([k, label]) => {
      const e = env[k];
      return '<span class="env-dot ' + (e ? e.status : "off") + '"><i></i>' + label + "</span>";
    }).join("");
  }
}

function openSettings() {
  const s = state.settings;
  const ap = appearance();
  const env = envMap();
  const envRows = [
    ["blender", "Blender", "blender_exe", "无头渲染与建模"],
    ["pipeline", "3D 加工管线", "pipeline_dir", "forge.py 重拓扑 / UV / 导出"],
    ["comfy", "ComfyUI 地址", "comfy_url", "本地图像生成服务"],
    ["comfy", "ComfyUI 目录", "comfy_dir", "用于一键启动"],
    ["ollama", "Ollama 地址", "ollama_url", "本地大模型规划"],
    ["hunyuan", "Hunyuan3D 地址", "hunyuan_url", "本地图生模型服务"],
    ["hunyuan", "Hunyuan3D 目录", "hunyuan_dir", "便携版启动脚本"],
    ["tripo", "Tripo Key", "tripo_key", "云端图生模型"],
    ["ue", "UE 编辑器", "ue_editor", "UnrealEditor.exe"],
    ["python", "Python", "python_exe", "运行 3d-pipeline"],
    ["", "工程根目录", "projects_root", "所有工程存放位置"],
  ];
  const rowsHtml = envRows.map(([key, label, field, hint]) => {
    const e = key ? env[key] : null;
    return (
      '<div class="env-row">' +
        '<div class="env-name"><span class="env-led ' + ((e && e.status) || "off") + '"></span>' + esc(label) + "</div>" +
        '<input class="input" data-env-field="' + field + '" value="' + esc(s.env[field] || "") + '" placeholder="' + esc(hint) + '">' +
        '<div class="row" style="gap:6px">' + envStatusPill(e) + "</div>" +
        '<div class="env-detail">' + esc((e && e.detail) || hint) + (e && e.version ? " · v" + e.version : "") + "</div>" +
      "</div>"
    );
  }).join("");

  modal(
    '<div class="sheet">' +
      '<div class="sheet-head"><h2>环境与模型</h2><span class="sub">填好路径后点「检测全部」；每一步都能单独指定模型</span><span class="spacer"></span>' +
        '<button class="icon-btn" data-close>✕</button></div>' +
      '<div class="sheet-body">' +
        '<div class="section-label">外观</div>' +
        '<div class="appearance-row">' +
          '<span class="ar-label">明暗</span>' +
          '<div class="swatches">' +
            ["dark", "light", "system"].map((m) =>
              '<button class="swatch' + (ap.mode === m ? " is-on" : "") + '" data-action="set-mode" data-set-mode="' + m + '">' +
                (m === "dark" ? "深色" : m === "light" ? "浅色" : "跟随系统") + "</button>").join("") +
          "</div>" +
          '<span class="ar-label">强调色</span>' +
          '<div class="swatches">' +
            ACCENTS.map((a) =>
              '<button class="swatch' + (ap.accent === a.key ? " is-on" : "") + '" data-action="set-accent" data-set-accent="' + a.key + '">' +
                '<i style="--sw:' + a.color + '"></i>' + a.label + "</button>").join("") +
          "</div>" +
          '<span class="ar-label">文字配色</span>' +
          '<div class="swatches">' +
            TEXTS.map((t) =>
              '<button class="swatch' + (ap.text === t.key ? " is-on" : "") + '" data-action="set-text" data-set-text="' + t.key + '">' +
                t.label + "</button>").join("") +
          "</div>" +
          '<span class="small muted">只换配色，不影响任何生成结果</span>' +
        "</div>" +
        '<div class="section-label">环境路径</div>' +
        '<div class="env-table">' + rowsHtml + "</div>" +
        '<div class="row wrap"><button class="btn" id="stDetect">检测全部</button>' +
          '<button class="btn ghost" id="stComfy">启动 ComfyUI</button>' +
          '<span class="small muted">检测会真实读取版本号与 HTTP 接口，几秒钟。</span></div>' +
        '<div class="section-label">本地与云端服务</div>' +
        '<div class="grid-2">' +
          '<div class="provider-block"><div class="pb-head"><b>ComfyUI</b>' + envStatusPill(env.comfy) + '</div>' +
            '<div class="field"><label>默认检查点</label><input class="input" data-provider="comfyui" data-key="checkpoint" value="' + esc(s.providers.comfyui.checkpoint) + '"></div>' +
            '<div class="field"><label>启动方式</label><select class="input" data-env-field="comfy_mode">' +
              '<option value="on-demand"' + ((s.env.comfy_mode || "on-demand") === "on-demand" ? " selected" : "") + '>按需启动（推荐 · 出图时自动拉起）</option>' +
              '<option value="always"' + (s.env.comfy_mode === "always" ? " selected" : "") + '>常驻（省等待 · 占用显存）</option>' +
              '<option value="never"' + (s.env.comfy_mode === "never" ? " selected" : "") + '>从不启动（只用程序化/缓存图）</option>' +
            "</select></div>" +
            '<div class="small muted">可用检查点：' + esc(((env.comfy && env.comfy.checkpoints) || []).join(" / ") || "未检测") + "</div></div>" +
          '<div class="provider-block"><div class="pb-head"><b>Ollama</b>' + envStatusPill(env.ollama) + '</div>' +
            '<div class="field"><label>默认模型</label><input class="input" data-provider="ollama" data-key="model" value="' + esc(s.providers.ollama.model) + '"></div>' +
            '<div class="small muted">已安装：' + esc(((env.ollama && env.ollama.models) || []).join(" / ") || "未检测") + "</div></div>" +
          '<div class="provider-block"><div class="pb-head"><b>云端对话 API</b>' + (s.providers.openai_chat.api_key ? '<span class="pill done"><i></i>已配置</span>' : '<span class="pill idle"><i></i>未配置</span>') + '</div>' +
            '<div class="field"><label>Base URL</label><input class="input" data-provider="openai_chat" data-key="base_url" value="' + esc(s.providers.openai_chat.base_url) + '"></div>' +
            '<div class="field"><label>模型</label><input class="input" data-provider="openai_chat" data-key="model" value="' + esc(s.providers.openai_chat.model) + '"></div>' +
            '<div class="field"><label>API Key</label><input class="input" type="password" data-provider="openai_chat" data-key="api_key" value="' + esc(s.providers.openai_chat.api_key) + '"></div></div>' +
          '<div class="provider-block"><div class="pb-head"><b>云端图像 API</b>' + envStatusPill(env.comfy) + '</div>' +
            '<div class="field"><label>Base URL</label><input class="input" data-provider="openai_image" data-key="base_url" value="' + esc(s.providers.openai_image.base_url) + '"></div>' +
            '<div class="field"><label>模型</label><input class="input" data-provider="openai_image" data-key="model" value="' + esc(s.providers.openai_image.model) + '"></div>' +
            '<div class="field"><label>API Key</label><input class="input" type="password" data-provider="openai_image" data-key="api_key" value="' + esc(s.providers.openai_image.api_key) + '"></div></div>' +
          '<div class="provider-block"><div class="pb-head"><b>视觉模型（读场景图）</b>' + (s.providers.vision.api_key ? '<span class="pill done"><i></i>已配置</span>' : '<span class="pill idle"><i></i>未配置</span>') + '<span class="pill idle">第 2 步用</span></div>' +
            '<div class="field"><label>Base URL</label><input class="input" data-provider="vision" data-key="base_url" value="' + esc(s.providers.vision.base_url) + '"></div>' +
            '<div class="field"><label>模型</label><input class="input" data-provider="vision" data-key="model" value="' + esc(s.providers.vision.model) + '"></div>' +
            '<div class="field"><label>API Key</label><input class="input" type="password" data-provider="vision" data-key="api_key" value="' + esc(s.providers.vision.api_key) + '"></div>' +
            '<div class="small muted">把选中的场景图发给视觉模型，让它按画面重建体块（DeepSeek 实测可用）。</div></div>' +
          '<div class="provider-block"><div class="pb-head"><b>3D 生成 · TRELLIS.2（推荐）</b>' + envStatusPill(env.trellis) + '</div>' +
            '<div class="field"><label>目标面数</label><input class="input" type="number" min="1000" max="300000" data-provider="trellis" data-key="faces" value="' + esc((s.providers.trellis || {}).faces ?? 80000) + '"></div>' +
            '<div class="field"><label>重网格分辨率</label><input class="input" type="number" min="32" max="1024" data-provider="trellis" data-key="remesh" value="' + esc((s.providers.trellis || {}).remesh ?? 256) + '"></div>' +
            '<div class="field"><label>法线贴图</label><input class="input" type="number" min="64" max="2048" data-provider="trellis" data-key="normal_map" value="' + esc((s.providers.trellis || {}).normal_map ?? 1024) + '"></div>' +
            '<div class="small muted">ComfyUI 0.41 原生实现：形状与 PBR 贴图由同一模型烘焙，不存在照片投影错位。5 个 int8 权重共约 9 GB，8 GB 卡实测峰值 7654 MiB，单件约 5–20 分钟（首次冷启动更久）；权重缺失或服务未启动时自动回退程序化建模。</div></div>' +
          '<div class="provider-block"><div class="pb-head"><b>3D 生成 · Hunyuan3D</b>' + envStatusPill(env.hunyuan) + '</div>' +
            '<div class="field"><label>采样步数</label><input class="input" type="number" min="1" max="20" data-provider="hunyuan" data-key="steps" value="' + esc((s.providers.hunyuan || {}).steps ?? 5) + '"></div>' +
            '<div class="field"><label>Octree 精度</label><input class="input" type="number" min="64" max="512" data-provider="hunyuan" data-key="octree" value="' + esc((s.providers.hunyuan || {}).octree ?? 128) + '"></div>' +
            '<div class="field"><label><input type="checkbox" data-provider="hunyuan" data-key="texture" ' + ((s.providers.hunyuan || {}).texture ? 'checked' : '') + '> 同时生成 PBR 纹理（本机实测不可用，已默认关闭）</label></div>' +
            '<div class="small muted">实测：纹理阶段还需 ~3 GB 权重与 ~21 GB 显存，8 GB 卡会退回裸网格并空等约 11 分钟；现在会预检后自动跳过，改用参考色 + 程序化 PBR 补色。模型自带贴图会原样保留，不再把参考照片正面投影到几何上。</div></div>' +
          '<div class="provider-block"><div class="pb-head"><b>Tripo 云端 3D</b>' + envStatusPill(env.tripo) + '</div>' +
            '<div class="field"><label>API Key</label><input class="input" type="password" data-env-field="tripo_key" value="' + esc(s.env.tripo_key) + '"></div>' +
            '<div class="field"><label>Base URL</label><input class="input" data-provider="tripo" data-key="base_url" value="' + esc(s.providers.tripo.base_url) + '"></div>' +
            '<div class="small muted">仿 Tripo 流程：上传参考图 → 建任务 → 轮询 → 下载 glb → 3d-pipeline 加工。</div></div>' +
          '<div class="provider-block"><div class="pb-head"><b>Hunyuan3D 本地</b>' + envStatusPill(env.hunyuan) + '</div>' +
            '<div class="field"><label>服务地址</label><input class="input" data-env-field="hunyuan_url" value="' + esc(s.env.hunyuan_url) + '"></div>' +
            '<div class="small muted">启动 Hunyuan3D 便携版里的「6-启动_API服务模式_带纹理功能.bat」后可用。</div></div>' +
        "</div>" +
        '<div class="section-label">每步默认模型</div>' +
        '<div class="env-table">' +
          [1, 2, 3, 4, 5, 6].map((n) => {
            const cfg = s.steps[String(n)];
            return '<div class="env-row" style="grid-template-columns:110px 1fr 1fr auto">' +
              '<div class="env-name">' + STEPS[n - 1].label + "</div>" +
              '<select class="select" data-step-provider="' + n + '">' +
                PROVIDER_SETS[stepKind(n)].map((k) => '<option value="' + k + '"' + (cfg.provider === k ? " selected" : "") + ">" + esc(PROVIDER_LABEL[k]) + "</option>").join("") +
              "</select>" +
              '<input class="input" data-step-model="' + n + '" value="' + esc(cfg.model || "") + '" placeholder="模型名（可留空）">' +
              '<span class="small muted">' + esc(STEPS[n - 1].hint) + "</span>" +
            "</div>";
          }).join("") +
        "</div>" +
      "</div>" +
      '<div class="sheet-foot"><span class="small muted">改动实时保存到 settings.json</span><span class="spacer"></span>' +
        '<button class="btn" id="stDetect2">检测全部</button>' +
        '<button class="btn ghost" data-close>关闭</button><button class="btn primary" id="stUse">完成</button></div>' +
    "</div>"
  );
  bindSettings();
}

function stepKind(n) {
  if (n === 1) return "image";
  if (n === 2 || n === 5) return "llm";
  if (n === 3 || n === 4) return "model3d";
  return "engine";
}

function bindSettings() {
  $("#stUse").addEventListener("click", closeModal);
  const d2 = $("#stDetect2");
  if (d2) d2.addEventListener("click", () => $("#stDetect").click());
  $("#stDetect").addEventListener("click", async () => {
    try {
      const res = await api("/api/env/detect", "POST", { settings: state.settings });
      state.env = res.entries;
      renderEnv();
      closeModal();
      openSettings();
      toast("检测完成", res.entries.map((e) => e.label + ":" + e.status).join(" · "));
    } catch (err) { toast("检测失败", String(err.message || err), "err"); }
  });
  $("#stComfy").addEventListener("click", async () => {
    try {
      const res = await api("/api/env/launch-comfy", "POST", {});
      toast(res.ok ? "已请求启动 ComfyUI" : "启动失败", res.detail, res.ok ? "ok" : "err");
    } catch (err) { toast("启动失败", String(err.message || err), "err"); }
  });
  $$("[data-env-field]").forEach((el) => {
    el.addEventListener("change", () => {
      state.settings.env[el.dataset.envField] = el.value.trim();
      saveSettings();
    });
  });
  $$("[data-provider]").forEach((el) => {
    el.addEventListener("change", () => {
      const numeric = new Set(["steps", "octree", "faces", "guidance", "chunks"]);
    const isNum = el.dataset.provider === "hunyuan" && numeric.has(el.dataset.key);
    state.settings.providers[el.dataset.provider][el.dataset.key] = isNum ? Number(el.value) || 0 : el.value.trim();
      saveSettings();
    });
  });
  $$("[data-step-provider]").forEach((el) => {
    el.addEventListener("change", () => {
      state.settings.steps[el.dataset.stepProvider].provider = el.value;
      saveSettings();
    });
  });
  $$("[data-step-model]").forEach((el) => {
    el.addEventListener("change", () => {
      state.settings.steps[el.dataset.stepModel].model = el.value.trim();
      saveSettings();
    });
  });
}

boot();
