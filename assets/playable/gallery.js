"use strict";
const en = new URLSearchParams(location.search).get("lang") === "en";
const t = text => text.split("|")[en ? 1 : 0] || text;
const $ = selector => document.querySelector(selector);
const games = new Map();
const dialog = $("dialog");
const playerURL = key => `#play/${key}`;
const gameURL = key => `games/${key}.html`;
const build = (tag, parent, text = "", cls = "") => {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = cls;
  parent.append(node);
  return node;
};
function link(parent, url, title, cls) {
  const a = build("a", parent, title, cls);
  a.href = url;
  return a;
}

function shot(row, key, title, action) {
  const a = link(row, playerURL(key), "", "shot");
  const img = build("img", a);
  img.alt = title;
  img.loading = "lazy";
  img.src = (["gems","flux","flux-sunset","zest"].includes(key) ? "" : "previews/") + key + ".webp";
  if (!row.closest(".pairs")) a.style.setProperty("--art", `url("${img.getAttribute("src")}")`);
  build("span", a, "▶ " + action);
}

function card(row, [key, title, hint], pair) {
  const original = pair && originals[key];
  const article = build("article", row);
  const shots = build("div", article, "", "shots");
  const actions = document.createElement("div");
  actions.className = "actions";
  if (original) {
    const before = t("原版|Original");
    games.set(original, [t(title) + " · " + before, t(hint)]);
    shot(shots, original, t(title), before);
    link(actions, playerURL(original), t("玩原版|Play original"));
  } else if (Object.hasOwn(sources,key)) {
    const src = sources[key];
    const label = src.endsWith(".mp4") ? "看输入视频|Input video" :
      src.endsWith(".webp") ? "看商品图|Product photo" : "打开商店页|Store page";
    const a = link(actions,src,t(label)+" ↗");
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    if (src.endsWith(".mp4")) {
      const video = build("video",shots);
      video.controls = true;
      video.playsInline = true;
      video.muted = true;
      video.preload = "none";
      video.poster = `inputs/${key}.webp`;
      video.src = src;
      video.setAttribute("aria-label",t(label));
    } else if (src.endsWith(".webp")) {
      const photo = build("img",a);
      photo.alt = t(title);
      photo.src = src;
      a.prepend(photo);
    }
  } else if (examples.includes(key)) {
    build("span",actions,t("开源示例|Example"));
  }
  games.set(key, [t(title),t(hint)]);
  shot(shots,key,t(title),original ? t("改版|Remix") : t("试玩|Play"));
  link(article,playerURL(key),t(title),"name");
  build("p",article,t(hint));
  link(actions,playerURL(key),original ? t("玩改版 →|Play remix →") : t("马上玩 →|Play now →"));
  article.append(actions);
}

document.documentElement.lang = en ? "en" : "zh-CN";
if (en) {
  $("#language").textContent = "中文";
  $("#language").href = "?lang=zh";
}
groups.forEach((group,i) => {
  link($("nav"),"#"+group.id,t(group.title).split("｜")[0]);
  const section = build("section",$("#collection"));
  section.id = group.id;
  const title = build("h2",section);
  build("span",title,`0${i+1}`);
  title.append(t(group.title));
  build("p",section,t(group.intro));
  group.sections.forEach(({label,items},j) => {
    build("h3",section,t(label));
    const pair = group.id === "remix" && j === 0;
    const video = items.every(([key])=>sources[key]?.endsWith(".mp4"));
    const grid = build("div",section,"",pair ? "grid pairs" :
      video ? "grid films" : items.length === 4 ? "grid four" : "grid");
    items.forEach(item=>card(grid,item,pair));
  });
});
for (const [mode, key] of [["文字需求|Text","kick"],["游戏录屏|Video","lantern"],["商店链接|URL","alpine-triples"],["已有试玩|HTML","abyss"]]) {
  const route = build("div",$("#routes"));
  const input = key === "abyss" ? playerURL(originals[key]) : sources[key];
  if (input) {
    const a = link(route,input,t(mode)+" ↗");
    if (input[0] !== "#") {
      a.target = "_blank";
      a.rel = "noopener noreferrer";
    }
  } else {
    build("span",route,t("文字：拉动棋子射门|Text: pull back to shoot"));
  }
  link(route,playerURL(key),"▶ " + games.get(key)[0],"start");
}
$("footer").textContent = t("项目演示版本 · 非投放包。广告中的商店跳转已停用。|Gallery builds, not campaign packages. Store exits are disabled in the demos.");
$("#restart").textContent = t("重玩|Restart");
$("#close").textContent = t("‹ 返回|‹ Back");
$("#download").textContent = t("下载 HTML|Save HTML");
function showGame() {
  const key = location.hash.slice("#play/".length);
  const stage = $("#stage");
  stage.replaceChildren();
  if (!location.hash.startsWith("#play/") || !games.has(key)) {
    dialog.close();
    return;
  }
  const [title,hint] = games.get(key);
  document.querySelectorAll("video").forEach(video=>video.pause());
  $("#title").textContent = title;
  $("#hint").textContent = hint;
  $("#download").href = gameURL(key);
  if (!dialog.open) dialog.showModal();
  const frame = document.createElement("iframe");
  frame.title = title;
  frame.setAttribute("sandbox","allow-scripts");
  if (key === "arena-hop") frame.className = "landscape";
  frame.src = gameURL(key);
  stage.append(frame);
}
function closeGame() {
  history.replaceState(null,"",location.pathname+location.search);
  showGame();
}
dialog.oncancel = event => {event.preventDefault();closeGame();};
$("#close").onclick = closeGame;
$("#restart").onclick = showGame;
window.addEventListener("hashchange",showGame);
showGame();
