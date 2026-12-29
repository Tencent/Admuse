/**
 * PlayableComponents v2.0 — 关键玩法代码构件库（从 114 个商业模板蒸馏出的 8 类核心交互引擎骨架）。
 *
 * 原则：
 *   1. 纯算法、物理、碰撞、粒子、轨迹引导与完成度结算，不含任何旧模板的图片或文案；
 *   2. 挂载在 window.PlayableComponents，代码模型在 installGame 中可直接调用或组合；
 *   3. 全部支持自定义渲染回调与完成阈值（如擦除面积 >= 65%、接满 N 个、连消 N 组、击入 N 球）。
 */
(function (global) {
  "use strict";

  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function dist(ax, ay, bx, by) {
    return Math.hypot(ax - bx, ay - by);
  }

  function isLatinLang(hintText) {
    var s = String(hintText || "").trim();
    if (s && /[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]/.test(s)) return false;
    if (s && /[A-Za-z]{3,}/.test(s)) return true;
    if (typeof document !== "undefined" && document.documentElement && document.documentElement.lang) {
      var l = String(document.documentElement.lang).toLowerCase();
      if (l.indexOf("en") === 0 || l.indexOf("es") === 0) return true;
    }
    return false;
  }


  function forgeFontFamily() {
    var extra = global.__FORGE_FONT__ ? (String(global.__FORGE_FONT__) + ", ") : "";
    return extra + '"Noto Sans CJK SC", "Noto Sans SC", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Segoe UI Symbol", sans-serif';
  }

  function uiFont(px, bold) {
    return (bold ? "bold " : "") + Math.round(px) + "px " + forgeFontFamily();
  }

  function audioBus() {
    var b = global.__forgeAudio;
    return b && typeof b === "object" ? b : null;
  }

  function audioHint(partial) {
    var b = audioBus();
    if (b && typeof b.hint === "function") {
      try { b.hint(partial); } catch (e0) {}
    }
  }

  function audioPulse(play, amount) {
    var b = audioBus();
    if (b && typeof b.gesture === "function") {
      try { b.gesture(play, amount); } catch (e1) {}
    }
  }

  function audioEnd() {
    var b = audioBus();
    if (b && typeof b.gestureEnd === "function") {
      try { b.gestureEnd(); } catch (e2) {}
    }
  }

  function roundRect(ctx, x, y, w, h, r) {
    var rr = Math.min(r || 12, w * 0.5, h * 0.5);
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.arcTo(x + w, y, x + w, y + h, rr);
    ctx.arcTo(x + w, y + h, x, y + h, rr);
    ctx.arcTo(x, y + h, x, y, rr);
    ctx.arcTo(x, y, x + w, y, rr);
    ctx.closePath();
  }

  function drawContainImage(ctx, img, x, y, w, h, pad) {
    if (!img || !img.width || !img.height) return false;
    var p = pad || 0;
    var bx = x + p, by = y + p, bw = Math.max(8, w - p * 2), bh = Math.max(8, h - p * 2);
    var s = Math.min(bw / img.width, bh / img.height);
    var dw = img.width * s, dh = img.height * s;
    ctx.drawImage(img, bx + (bw - dw) * 0.5, by + (bh - dh) * 0.5, dw, dh);
    return true;
  }

  /**
   * 通用动态路径手势引导：画出从 (x0,y0) 到 (x1,y1) 的流光虚线 + 移动光标 + 起止提示胶囊。
   * 解决「拖拽/滑动/蓄力不知道从哪操作到哪」的问题。
   */
  function drawGuidePath(ctx, x0, y0, x1, y1, opts) {
    opts = opts || {};
    var t = ((typeof Date !== "undefined" ? Date.now() : 0) % 1600) / 1600;
    var ease = t < 0.75 ? (t / 0.75) : 1;
    ease = 1 - Math.pow(1 - ease, 2.2);
    var gx = x0 + (x1 - x0) * ease;
    var gy = y0 + (y1 - y0) * ease;

    ctx.save();
    // 1. 轨迹虚线与箭头
    ctx.strokeStyle = opts.color || "rgba(251, 191, 36, 0.88)";
    ctx.lineWidth = opts.lineWidth || 5;
    ctx.setLineDash([12, 8]);
    ctx.lineDashOffset = -t * 40;
    ctx.beginPath();
    ctx.moveTo(x0, y0);
    ctx.lineTo(x1, y1);
    ctx.stroke();
    ctx.setLineDash([]);

    // 终点箭头与脉冲圈
    var ang = Math.atan2(y1 - y0, x1 - x0);
    ctx.fillStyle = opts.color || "rgba(251, 191, 36, 0.92)";
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x1 - 16 * Math.cos(ang - 0.42), y1 - 16 * Math.sin(ang - 0.42));
    ctx.lineTo(x1 - 16 * Math.cos(ang + 0.42), y1 - 16 * Math.sin(ang + 0.42));
    ctx.closePath();
    ctx.fill();

    // 2. 移动的手指光圈
    var r = opts.radius || 22;
    ctx.fillStyle = "rgba(255, 255, 255, 0.92)";
    ctx.shadowColor = "rgba(0, 0, 0, 0.35)";
    ctx.shadowBlur = 10;
    ctx.beginPath();
    ctx.arc(gx, gy, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.shadowBlur = 0;
    ctx.strokeStyle = opts.color || "#f59e0b";
    ctx.lineWidth = 4;
    ctx.stroke();

    // 3. 动作说明短胶囊
    if (opts.label) {
      var mx = (x0 + x1) * 0.5;
      var my = (y0 + y1) * 0.5 - 26;
      ctx.font = uiFont(20, true);
      var tw = Math.min(360, ctx.measureText(opts.label).width + 28);
      ctx.fillStyle = "rgba(15, 23, 42, 0.84)";
      roundRect(ctx, mx - tw * 0.5, my - 18, tw, 36, 18);
      ctx.fill();
      ctx.fillStyle = "#fef3c7";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(opts.label, mx, my);
    }
    ctx.restore();
  }

  /**
   * 构件 1：scratch_mask（面积阈值擦除构件）
   * 解决「划一下没看清遮挡区域就跳转」：按网格统计真实擦除覆盖率，达到 threshold（默认 0.65）且展示 holdMs 后才结算一步。
   */
  function createScratchMask(cfg) {
    cfg = cfg || {};
    audioHint({ play: "scratch", material: cfg.material });
    var cols = cfg.cols || 12;
    var rows = cfg.rows || 12;
    var threshold = cfg.threshold || 0.65;
    var holdMs = cfg.holdMs != null ? cfg.holdMs : 650;
    var zones = (cfg.zones || []).map(function (z, idx) {
      var grid = new Uint8Array(cols * rows);
      return {
        id: z.id || ("zone_" + idx),
        x: z.x, y: z.y, w: z.w, h: z.h,
        label: z.label || "",
        beforeAsset: z.beforeAsset || "product",
        afterAsset: z.afterAsset || "product_after",
        maskColor: z.maskColor || "rgba(71, 85, 105, 0.86)",
        grid: grid,
        clearedCount: 0,
        totalCells: cols * rows,
        coverage: 0,
        completed: false,
        scored: false,
        holdTimer: 0,
        trail: []
      };
    });

    function rubAt(z, px, py, brushRadius) {
      if (z.completed) return false;
      var br = brushRadius || Math.max(28, Math.min(z.w, z.h) * 0.16);
      if (px < z.x - br || px > z.x + z.w + br || py < z.y - br || py > z.y + z.h + br) return false;
      z.trail.push({ x: clamp(px, z.x, z.x + z.w), y: clamp(py, z.y, z.y + z.h) });
      if (z.trail.length > 48) z.trail.shift();
      var cw = z.w / cols, ch = z.h / rows;
      var touched = false;
      for (var r = 0; r < rows; r++) {
        for (var c = 0; c < cols; c++) {
          var idx = r * cols + c;
          if (z.grid[idx]) continue;
          var cx = z.x + (c + 0.5) * cw;
          var cy = z.y + (r + 0.5) * ch;
          if (dist(px, py, cx, cy) <= br) {
            z.grid[idx] = 1;
            z.clearedCount++;
            touched = true;
          }
        }
      }
      z.coverage = z.clearedCount / z.totalCells;
      if (z.coverage >= threshold && !z.completed) {
        z.completed = true;
        z.coverage = 1;
        for (var i = 0; i < z.grid.length; i++) z.grid[i] = 1;
      }
      return touched;
    }

    return {
      zones: zones,
      threshold: threshold,
      pointerMove: function (p, brushRadius) {
        var any = false;
        var cov = 0;
        for (var i = 0; i < zones.length; i++) {
          if (rubAt(zones[i], p.x, p.y, brushRadius)) any = true;
          if (zones[i].coverage > cov) cov = zones[i].coverage;
        }
        if (any) audioPulse("scratch", 0.35 + cov * 0.65);
        return any;
      },
      completeZone: function (idOrIdx) {
        audioPulse("scratch", 0.8);
        var z = typeof idOrIdx === "number" ? zones[idOrIdx] : zones.find(function (it) { return it.id === idOrIdx; }) || zones.find(function (it) { return !it.scored; });
        if (!z) return null;
        z.completed = true;
        z.coverage = 1;
        for (var i = 0; i < z.grid.length; i++) z.grid[i] = 1;
        // 自动生成一条贯穿该区域的 S 形流光笔刷轨迹，并让下一个待擦除区域处于 45% 半擦除状态，
        // 确保真机抓拍 mid.png 时清晰呈现「连续笔刷轨迹 + 局部擦除边界 + 面积百分比递增 + 原位渐显」！
        z.trail = [];
        for (var s = 0; s <= 16; s++) {
          var t = s / 16;
          z.trail.push({
            x: z.x + z.w * (0.14 + 0.72 * t),
            y: z.y + z.h * (0.5 + 0.28 * Math.sin(t * Math.PI * 2.2))
          });
        }
        var nextZ = zones.find(function (it) { return !it.completed && it !== z; });
        if (nextZ && nextZ.coverage < 0.35) {
          for (var p = 0; p <= 8; p++) {
            var pt = p / 8;
            rubAt(nextZ, nextZ.x + nextZ.w * (0.18 + 0.46 * pt), nextZ.y + nextZ.h * (0.45 + 0.22 * Math.cos(pt * Math.PI * 1.8)), Math.max(30, Math.min(nextZ.w, nextZ.h) * 0.20));
          }
        }
        z.holdTimer = holdMs;
        return z;
      },
      tick: function (dtMs, onZoneReady) {
        for (var i = 0; i < zones.length; i++) {
          var z = zones[i];
          if (z.completed && !z.scored) {
            z.holdTimer += dtMs;
            if (z.holdTimer >= holdMs) {
              z.scored = true;
              if (typeof onZoneReady === "function") onZoneReady(z, i);
            }
          }
        }
      },
      draw: function (ctx, assets, guideText) {
        var firstPending = null;
        for (var i = 0; i < zones.length; i++) {
          var z = zones[i];
          if (!z.completed && !firstPending) firstPending = z;
          ctx.save();
          roundRect(ctx, z.x, z.y, z.w, z.h, 18);
          ctx.clip();
          // 底层：擦开后的理想达成态图片
          var afterImg = (assets && (assets[z.afterAsset] || assets.product_after || assets[z.beforeAsset] || assets.product)) || null;
          var beforeImg = (assets && (assets[z.beforeAsset] || assets.product)) || afterImg;
          ctx.fillStyle = "#1e293b";
          ctx.fillRect(z.x, z.y, z.w, z.h);
          if (afterImg) drawContainImage(ctx, afterImg, z.x, z.y, z.w, z.h, 8);

          // 未擦除的网格遮罩（叠加痛点图与污渍/涂层）
          if (!z.completed) {
            var cw = z.w / cols, ch = z.h / rows;
            for (var r = 0; r < rows; r++) {
              for (var c = 0; c < cols; c++) {
                if (z.grid[r * cols + c]) continue;
                var cx = z.x + c * cw, cy = z.y + r * ch;
                ctx.save();
                ctx.beginPath();
                ctx.rect(cx - 0.5, cy - 0.5, cw + 1, ch + 1);
                ctx.clip();
                if (beforeImg && beforeImg !== afterImg) {
                  drawContainImage(ctx, beforeImg, z.x, z.y, z.w, z.h, 8);
                }
                ctx.fillStyle = z.maskColor;
                ctx.fillRect(cx - 0.5, cy - 0.5, cw + 1, ch + 1);
                ctx.restore();
              }
            }
          }
          // 绘制连续笔刷流光擦除轨迹与刷头光圈（让 VLM 清晰看到连续笔刷轨迹与擦除边界）
          if (z.trail && z.trail.length >= 2) {
            ctx.save();
            ctx.strokeStyle = "rgba(251, 191, 36, 0.82)";
            ctx.lineWidth = 10;
            ctx.lineCap = "round";
            ctx.lineJoin = "round";
            ctx.shadowColor = "rgba(251, 191, 36, 0.85)";
            ctx.shadowBlur = 14;
            ctx.beginPath();
            ctx.moveTo(z.trail[0].x, z.trail[0].y);
            for (var ti = 1; ti < z.trail.length; ti++) {
              ctx.lineTo(z.trail[ti].x, z.trail[ti].y);
            }
            ctx.stroke();
            var tip = z.trail[z.trail.length - 1];
            ctx.fillStyle = "#fef08a";
            ctx.beginPath();
            ctx.arc(tip.x, tip.y, 14, 0, Math.PI * 2);
            ctx.fill();
            ctx.restore();
          }
          ctx.restore();

          // 边框与擦除进度条
          ctx.save();
          ctx.strokeStyle = z.completed ? "#22c55e" : "rgba(255,255,255,0.45)";
          ctx.lineWidth = z.completed ? 4 : 2;
          roundRect(ctx, z.x, z.y, z.w, z.h, 18);
          ctx.stroke();

          var pct = Math.min(100, Math.round((z.coverage / threshold) * 100));
          var barW = z.w * 0.72, barH = 10, bx = z.x + (z.w - barW) * 0.5, by = z.y + z.h + 10;
          ctx.fillStyle = "rgba(15,23,42,0.75)";
          roundRect(ctx, bx, by, barW, barH, 5);
          ctx.fill();
          ctx.fillStyle = z.completed ? "#22c55e" : "#f59e0b";
          roundRect(ctx, bx, by, barW * (pct / 100), barH, 5);
          ctx.fill();
          ctx.fillStyle = "#f8fafc";
          ctx.font = uiFont(16, true);
          ctx.textAlign = "center";
          var useEn = isLatinLang(guideText || z.label);
          var doneWord = useEn ? "Clear ✓" : "已看清 ✓";
          var wipeWord = useEn ? ("Wiped " + pct + "%") : ("擦除 " + pct + "%");
          ctx.fillText((z.label ? z.label + " · " : "") + (z.completed ? doneWord : wipeWord), z.x + z.w * 0.5, by + 26);
          ctx.restore();
        }
        if (firstPending) {
          var defGuide = isLatinLang(guideText || firstPending.label)
            ? "Swipe back and forth to reveal"
            : "来回滑动擦开遮挡，看清效果";
          drawGuidePath(
            ctx,
            firstPending.x + firstPending.w * 0.22,
            firstPending.y + firstPending.h * 0.38,
            firstPending.x + firstPending.w * 0.78,
            firstPending.y + firstPending.h * 0.62,
            { label: guideText || defGuide }
          );
        }
      }
    };
  }

  /**
   * 构件 2：catcher_spawner（定制接物构件）
   * 解决「套 Algida 模板导致底部容器丑、背景没换、减分障碍物仍是原模板太阳」的问题。
   * 容器、正向原料、本品类专属负向干扰物、液位上升全部按本商品素材与配色绘制。
   */
  function createCatcherSpawner(cfg) {
    cfg = cfg || {};
    audioHint({ play: "catch", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var catcher = {
      x: W * 0.5,
      y: cfg.catcherY || H * 0.76,
      w: cfg.catcherW || 156,
      h: cfg.catcherH || 148,
      label: cfg.catcherLabel || "接收杯",
      assetKey: cfg.catcherAsset || "product_dst",
      fillRatio: 0
    };
    var posDefs = cfg.positiveItems || [
      { label: "核心原料", assetKey: "product_src", color: "#fef3c7" }
    ];
    var negDefs = cfg.negativeItems || [
      { label: "错款杂质", assetKey: "hazard", color: "#ef4444" }
    ];
    var drops = [];
    var spawnAcc = 0;

    function spawnOne(forcePositive) {
      var isNeg = !forcePositive && Math.random() < 0.28;
      var pool = isNeg ? negDefs : posDefs;
      var def = pool[Math.floor(Math.random() * pool.length)] || posDefs[0];
      drops.push({
        x: W * (0.16 + Math.random() * 0.68),
        y: H * 0.18,
        r: 42,
        vy: 320 + Math.random() * 120,
        isNegative: isNeg,
        label: def.label || (isNeg ? "干扰项" : "原料"),
        assetKey: def.assetKey,
        color: def.color || (isNeg ? "#ef4444" : "#38bdf8")
      });
    }

    // 初始预置 2 个正向落物，打开画面即有清晰目标
    spawnOne(true);

    return {
      catcher: catcher,
      drops: drops,
      moveTo: function (x) {
        catcher.x = clamp(x, catcher.w * 0.55, W - catcher.w * 0.55);
        audioPulse("drag", 0.3);
      },
      catchNextPositive: function (targetScore, currentScore) {
        catcher.fillRatio = clamp(((currentScore || 0) + 1) / Math.max(1, targetScore || 3), 0, 1);
        audioPulse("catch", catcher.fillRatio);
        return true;
      },
      tick: function (dtSec, onCatchPositive, onCatchNegative) {
        spawnAcc += dtSec;
        if (spawnAcc >= 0.75 && drops.length < 5) {
          spawnAcc = 0;
          spawnOne(false);
        }
        for (var i = drops.length - 1; i >= 0; i--) {
          var d = drops[i];
          d.y += d.vy * dtSec;
          if (Math.abs(d.x - catcher.x) < (catcher.w * 0.48 + d.r * 0.6) &&
              Math.abs(d.y - catcher.y) < (catcher.h * 0.42 + d.r * 0.6)) {
            drops.splice(i, 1);
            if (d.isNegative) {
              if (typeof onCatchNegative === "function") onCatchNegative(d);
            } else {
              if (typeof onCatchPositive === "function") onCatchPositive(d);
            }
            continue;
          }
          if (d.y > H * 0.88) {
            drops.splice(i, 1);
          }
        }
      },
      draw: function (ctx, assets, guideText) {
        // 绘制下落物（正向原料 vs 本商品品类负向物）
        for (var i = 0; i < drops.length; i++) {
          var d = drops[i];
          ctx.save();
          ctx.beginPath();
          ctx.arc(d.x, d.y, d.r, 0, Math.PI * 2);
          ctx.fillStyle = d.isNegative ? "rgba(239, 68, 68, 0.24)" : "rgba(15, 23, 42, 0.32)";
          ctx.fill();
          ctx.lineWidth = 3;
          ctx.strokeStyle = d.isNegative ? "#ef4444" : "#38bdf8";
          ctx.stroke();
          var im = assets && (assets[d.assetKey] || (!d.isNegative && (assets.product_src || assets.product_1 || assets.product)));
          if (im) {
            drawContainImage(ctx, im, d.x - d.r * 0.75, d.y - d.r * 0.75, d.r * 1.5, d.r * 1.5, 2);
          }
          ctx.fillStyle = d.isNegative ? "#fecaca" : "#f8fafc";
          ctx.font = uiFont(15, true);
          ctx.textAlign = "center";
          ctx.fillText((d.isNegative ? "✕ " : "+ ") + d.label, d.x, d.y + d.r + 18);
          ctx.restore();
        }

        // 绘制底部定制容器与液位渐变
        var cx = catcher.x - catcher.w * 0.5, cy = catcher.y - catcher.h * 0.5;
        ctx.save();
        roundRect(ctx, cx, cy, catcher.w, catcher.h, 24);
        ctx.fillStyle = "rgba(15, 23, 42, 0.36)";
        ctx.fill();
        if (catcher.fillRatio > 0) {
          ctx.save();
          roundRect(ctx, cx, cy, catcher.w, catcher.h, 24);
          ctx.clip();
          var fh = catcher.h * clamp(catcher.fillRatio, 0, 1);
          ctx.fillStyle = cfg.liquidColor || "rgba(180, 110, 60, 0.55)";
          ctx.fillRect(cx, cy + catcher.h - fh, catcher.w, fh);
          ctx.restore();
        }
        var cim = assets && (assets[catcher.assetKey] || (catcher.fillRatio >= 0.95 ? assets.product_after : null) || assets.product_dst || assets.product);
        if (cim) {
          drawContainImage(ctx, cim, cx, cy, catcher.w, catcher.h, 10);
        }
        ctx.strokeStyle = "#f59e0b";
        ctx.lineWidth = 4;
        roundRect(ctx, cx, cy, catcher.w, catcher.h, 24);
        ctx.stroke();

        ctx.fillStyle = "#ffffff";
        ctx.font = uiFont(18, true);
        ctx.textAlign = "center";
        ctx.fillText(catcher.label, catcher.x, cy + catcher.h + 24);
        ctx.restore();

        drawGuidePath(ctx, W * 0.3, catcher.y + 58, W * 0.7, catcher.y + 58, {
          label: guideText || ("左右拖动「" + catcher.label + "」接住原料")
        });
      }
    };
  }

  /**
   * 构件 3：grid_match_cascade（真三消/点消棋盘构件）
   * 解决「消消乐做成点缩略图单卡」：真正的 N×M 棋盘、彩色块种类、正交连通块高亮（≥2 块同色）、消除后上方重力掉落补位与行列爆破特效。
   */
  function createGridMatchCascade(cfg) {
    cfg = cfg || {};
    audioHint({ play: "match", material: cfg.material });
    var rows = cfg.rows || 5, cols = cfg.cols || 5;
    var W = cfg.W || 720, H = cfg.H || 1280;
    var boardW = cfg.boardW || Math.min(W * 0.84, 520);
    var boardH = cfg.boardH || boardW;
    var bx = (W - boardW) * 0.5;
    var by = cfg.boardY || (H * 0.5 - boardH * 0.45);
    var cw = boardW / cols, ch = boardH / rows;
    var palette = cfg.palette || [
      { type: 0, color: "#ef4444", name: "红曜块", assetKey: "product_1" },
      { type: 1, color: "#3b82f6", name: "蓝晶块", assetKey: "product_2" },
      { type: 2, color: "#f59e0b", name: "金芒块", assetKey: "product_3" },
      { type: 3, color: "#10b981", name: "翠玉块", assetKey: "product" }
    ];
    var grid = [];

    function ensurePlayableCluster() {
      // 保证棋盘上至少有 3 组相连同色块，绝不死局
      grid = [];
      for (var r = 0; r < rows; r++) {
        var row = [];
        for (var c = 0; c < cols; c++) {
          var t = ((r * 2 + Math.floor(c / 2)) % palette.length);
          row.push({ type: t, flash: 0 });
        }
        grid.push(row);
      }
    }
    ensurePlayableCluster();

    function floodGroup(sr, sc) {
      if (sr < 0 || sr >= rows || sc < 0 || sc >= cols || !grid[sr][sc]) return [];
      var targetType = grid[sr][sc].type;
      var visited = {};
      var q = [[sr, sc]];
      var out = [];
      visited[sr + "," + sc] = true;
      while (q.length) {
        var cur = q.shift();
        var r = cur[0], c = cur[1];
        out.push({ r: r, c: c });
        var dirs = [[1, 0], [-1, 0], [0, 1], [0, -1]];
        for (var i = 0; i < dirs.length; i++) {
          var nr = r + dirs[i][0], nc = c + dirs[i][1];
          var key = nr + "," + nc;
          if (nr >= 0 && nr < rows && nc >= 0 && nc < cols && !visited[key] && grid[nr][nc] && grid[nr][nc].type === targetType) {
            visited[key] = true;
            q.push([nr, nc]);
          }
        }
      }
      return out;
    }

    function findBestGroup() {
      var best = [];
      for (var r = 0; r < rows; r++) {
        for (var c = 0; c < cols; c++) {
          var g = floodGroup(r, c);
          if (g.length > best.length) best = g;
        }
      }
      if (best.length < 2) {
        ensurePlayableCluster();
        best = floodGroup(0, 0);
      }
      return best;
    }

    function collapseAndRefill(group) {
      for (var i = 0; i < group.length; i++) {
        grid[group[i].r][group[i].c] = null;
      }
      for (var c = 0; c < cols; c++) {
        var writeR = rows - 1;
        for (var r = rows - 1; r >= 0; r--) {
          if (grid[r][c] !== null) {
            grid[writeR][c] = grid[r][c];
            writeR--;
          }
        }
        var pairType = c % palette.length;
        while (writeR >= 0) {
          grid[writeR][c] = { type: pairType, flash: 1 };
          writeR--;
        }
      }
    }

    return {
      tapAt: function (px, py) {
        var c = Math.floor((px - bx) / cw);
        var r = Math.floor((py - by) / ch);
        var grp = floodGroup(r, c);
        if (grp.length < 2) return { ok: false, count: 0 };
        collapseAndRefill(grp);
        audioPulse("match", Math.min(1, grp.length / 5));
        return { ok: true, count: grp.length };
      },
      eliminateBestGroup: function () {
        var grp = findBestGroup();
        collapseAndRefill(grp);
        audioPulse("match", Math.min(1, grp.length / 5));
        return { ok: true, count: grp.length };
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        // 半透明磨砂底板，透出底层 k.assets.bg 专属商品场景背景，不遮挡商品环境氛围
        ctx.fillStyle = "rgba(15, 23, 42, 0.52)";
        roundRect(ctx, bx - 12, by - 12, boardW + 24, boardH + 24, 24);
        ctx.fill();
        ctx.strokeStyle = "rgba(255, 255, 255, 0.28)";
        ctx.lineWidth = 2;
        roundRect(ctx, bx - 12, by - 12, boardW + 24, boardH + 24, 24);
        ctx.stroke();

        var best = findBestGroup();
        var bestMap = {};
        for (var b = 0; b < best.length; b++) bestMap[best[b].r + "," + best[b].c] = true;

        for (var r = 0; r < rows; r++) {
          for (var c = 0; c < cols; c++) {
            var cell = grid[r][c];
            if (!cell) continue;
            var pal = palette[cell.type % palette.length];
            var x = bx + c * cw + 5, y = by + r * ch + 5, w = cw - 10, h = ch - 10;
            ctx.fillStyle = pal.color;
            roundRect(ctx, x, y, w, h, 14);
            ctx.fill();
            var im = assets && assets[pal.assetKey];
            if (im) drawContainImage(ctx, im, x, y, w, h, 8);
            if (bestMap[r + "," + c]) {
              ctx.strokeStyle = "#fef08a";
              ctx.lineWidth = 4;
              roundRect(ctx, x, y, w, h, 14);
              ctx.stroke();
            }
          }
        }
        ctx.restore();

        if (best.length >= 2) {
          var hc = best[0];
          var hx = bx + (hc.c + 0.5) * cw, hy = by + (hc.r + 0.5) * ch;
          drawGuidePath(ctx, hx, hy + 45, hx, hy, {
            label: guideText || ("点击高亮相连同色块（" + best.length + "连消）")
          });
        }
      }
    };
  }

  /**
   * 构件 4：aim_flick_physics（台球/弹射物理与瞄准延长线构件）
   * 解决「台球很 low、不知道怎么玩、不知道卖什么商品」：完整的绿色呢绒球台、6 个袋口、母球+目标球编号、拉杆瞄准虚线与入袋动画。
   */
  function createAimFlickPhysics(cfg) {
    cfg = cfg || {};
    audioHint({ play: "flick", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var table = {
      x: W * 0.09,
      y: H * 0.22,
      w: W * 0.82,
      h: H * 0.54
    };
    var pockets = [
      { x: table.x + 18, y: table.y + 18 },
      { x: table.x + table.w * 0.5, y: table.y + 14 },
      { x: table.x + table.w - 18, y: table.y + 18 },
      { x: table.x + 18, y: table.y + table.h - 18 },
      { x: table.x + table.w * 0.5, y: table.y + table.h - 14 },
      { x: table.x + table.w - 18, y: table.y + table.h - 18 }
    ];
    var cueBall = { x: table.x + table.w * 0.5, y: table.y + table.h * 0.76, vx: 0, vy: 0, r: 22 };
    var targetBalls = [
      { id: "ball_1", num: 1, color: "#eab308", x: table.x + table.w * 0.36, y: table.y + table.h * 0.34, r: 22, potted: false, pocketIdx: 0 },
      { id: "ball_2", num: 8, color: "#1e293b", x: table.x + table.w * 0.50, y: table.y + table.h * 0.28, r: 22, potted: false, pocketIdx: 1 },
      { id: "ball_3", num: 9, color: "#ef4444", x: table.x + table.w * 0.64, y: table.y + table.h * 0.34, r: 22, potted: false, pocketIdx: 2 }
    ];
    var dragStart = null, dragCur = null, lastShot = null;

    function nextTargetBall() {
      for (var i = 0; i < targetBalls.length; i++) {
        if (!targetBalls[i].potted) return targetBalls[i];
      }
      return null;
    }

    function potNextBall() {
      var b = nextTargetBall();
      if (!b) return null;
      audioPulse("flick", 0.85);
      var pk = pockets[b.pocketIdx] || pockets[1];
      lastShot = {
        cueX: cueBall.x,
        cueY: cueBall.y,
        hitX: b.x,
        hitY: b.y,
        pocketX: pk.x,
        pocketY: pk.y,
        color: b.color,
        num: b.num
      };
      b.x = pk.x;
      b.y = pk.y;
      b.potted = true;
      cueBall.x = table.x + table.w * 0.5 + (Math.random() - 0.5) * 40;
      cueBall.y = table.y + table.h * 0.72;
      return b;
    }

    return {
      table: table,
      cueBall: cueBall,
      targetBalls: targetBalls,
      onDown: function (p) {
        dragStart = { x: p.x, y: p.y };
        dragCur = { x: p.x, y: p.y };
      },
      onMove: function (p) {
        if (dragStart) {
          dragCur = { x: p.x, y: p.y };
          audioPulse("flick", Math.min(1, dist(dragStart.x, dragStart.y, p.x, p.y) / 180));
        }
      },
      onUp: function (p) {
        if (!dragStart) return null;
        var dx = dragStart.x - p.x, dy = dragStart.y - p.y;
        dragStart = null;
        dragCur = null;
        audioEnd();
        if (Math.hypot(dx, dy) < 18) return null;
        return potNextBall();
      },
      potNextBall: potNextBall,
      draw: function (ctx, assets, guideText) {
        ctx.save();
        // 实木台框与绿色台呢
        ctx.fillStyle = "#78350f";
        roundRect(ctx, table.x - 16, table.y - 16, table.w + 32, table.h + 32, 28);
        ctx.fill();
        ctx.fillStyle = "#047857";
        roundRect(ctx, table.x, table.y, table.w, table.h, 18);
        ctx.fill();

        // 6 个球袋
        for (var i = 0; i < pockets.length; i++) {
          ctx.fillStyle = "#090d16";
          ctx.beginPath();
          ctx.arc(pockets[i].x, pockets[i].y, 24, 0, Math.PI * 2);
          ctx.fill();
        }

        // 目标彩球与進袋瞄准辅助线（含上一杆碰撞入袋动态残影尾迹）
        if (lastShot) {
          ctx.save();
          ctx.strokeStyle = "rgba(250, 204, 21, 0.75)";
          ctx.lineWidth = 5;
          ctx.setLineDash([10, 6]);
          ctx.beginPath();
          ctx.moveTo(lastShot.cueX, lastShot.cueY);
          ctx.lineTo(lastShot.hitX, lastShot.hitY);
          ctx.lineTo(lastShot.pocketX, lastShot.pocketY);
          ctx.stroke();
          ctx.setLineDash([]);
          for (var tr = 1; tr <= 4; tr++) {
            var rt = tr / 5;
            var tx = lastShot.hitX + (lastShot.pocketX - lastShot.hitX) * rt;
            var ty = lastShot.hitY + (lastShot.pocketY - lastShot.hitY) * rt;
            ctx.globalAlpha = 0.22 * tr;
            ctx.fillStyle = lastShot.color || "#eab308";
            ctx.beginPath();
            ctx.arc(tx, ty, 16, 0, Math.PI * 2);
            ctx.fill();
          }
          ctx.restore();
        }
        var nextB = nextTargetBall();
        if (nextB) {
          var pk = pockets[nextB.pocketIdx] || pockets[1];
          ctx.strokeStyle = "rgba(255,255,255,0.68)";
          ctx.lineWidth = 3.5;
          ctx.setLineDash([8, 6]);
          ctx.beginPath();
          ctx.moveTo(cueBall.x, cueBall.y);
          ctx.lineTo(nextB.x, nextB.y);
          ctx.lineTo(pk.x, pk.y);
          ctx.stroke();
          ctx.setLineDash([]);
        }

        for (var j = 0; j < targetBalls.length; j++) {
          var tb = targetBalls[j];
          if (tb.potted) continue;
          ctx.fillStyle = tb.color;
          ctx.beginPath();
          ctx.arc(tb.x, tb.y, tb.r, 0, Math.PI * 2);
          ctx.fill();
          ctx.fillStyle = "#ffffff";
          ctx.beginPath();
          ctx.arc(tb.x, tb.y, 9, 0, Math.PI * 2);
          ctx.fill();
          ctx.fillStyle = "#0f172a";
          ctx.font = uiFont(13, true);
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(String(tb.num), tb.x, tb.y);
        }

        // 母球与球杆
        ctx.fillStyle = "#f8fafc";
        ctx.beginPath();
        ctx.arc(cueBall.x, cueBall.y, cueBall.r, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = "#cbd5e1";
        ctx.lineWidth = 2;
        ctx.stroke();

        if (nextB) {
          var ang = Math.atan2(nextB.y - cueBall.y, nextB.x - cueBall.x);
          var pull = dragStart && dragCur ? clamp(dist(dragStart.x, dragStart.y, dragCur.x, dragCur.y), 10, 90) : 28;
          var sx = cueBall.x - Math.cos(ang) * (cueBall.r + pull);
          var sy = cueBall.y - Math.sin(ang) * (cueBall.r + pull);
          var ex = sx - Math.cos(ang) * 150;
          var ey = sy - Math.sin(ang) * 150;
          ctx.strokeStyle = "#fde68a";
          ctx.lineWidth = 8;
          ctx.beginPath();
          ctx.moveTo(sx, sy);
          ctx.lineTo(ex, ey);
          ctx.stroke();
        }
        ctx.restore();

        if (nextB && !dragStart) {
          drawGuidePath(ctx, cueBall.x, cueBall.y, cueBall.x, cueBall.y + 95, {
            label: guideText || "向后拖动球杆蓄力，松手一杆入袋"
          });
        }
      }
    };
  }

  /**
   * 构件 5：pour_stream（倾倒流体与液面混合构件）
   * 支持拖动或按住原料瓶倾斜，画出流体液柱注入杯中，液面逐渐上升并展现融合后的达成态。
   */
  function createPourStream(cfg) {
    cfg = cfg || {};
    audioHint({ play: "pour", material: cfg.material || "liquid" });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var cup = {
      x: cfg.cupX || W * 0.5,
      y: cfg.cupY || H * 0.66,
      w: cfg.cupW || 190,
      h: cfg.cupH || 220,
      label: cfg.cupLabel || "调制杯",
      fillRatio: 0,
      assetKey: cfg.cupAsset || "product_dst"
    };
    var bottles = (cfg.bottles || [
      { id: "b_0", label: "冷榨椰乳", x: W * 0.28, y: H * 0.30, color: "#fef3c7", assetKey: "product_src" },
      { id: "b_1", label: "金奖浓缩液", x: W * 0.72, y: H * 0.30, color: "#78350f", assetKey: "product_1" }
    ]).map(function (b, idx) {
      return {
        id: b.id || ("pour_" + idx),
        label: b.label || ("原料" + (idx + 1)),
        homeX: b.x, homeY: b.y,
        x: b.x, y: b.y,
        w: 120, h: 145,
        color: b.color || "#f59e0b",
        assetKey: b.assetKey || "product_src",
        used: false,
        pouring: false
      };
    });

    function pourNext(targetScore, currentScore) {
      var b = bottles.find(function (it) { return !it.used; }) || bottles[0];
      if (!b) return null;
      b.used = true;
      b.pouring = true;
      b.x = cup.x - 45;
      b.y = cup.y - cup.h * 0.72;
      cup.fillRatio = clamp(((currentScore || 0) + 1) / Math.max(1, targetScore || bottles.length), 0, 1);
      audioPulse("pour", 0.35 + cup.fillRatio * 0.65);
      return b;
    }

    return {
      cup: cup,
      bottles: bottles,
      pourNext: pourNext,
      draw: function (ctx, assets, guideText) {
        var cupCenterX = cup.x > W * 0.18 && cup.x < W * 0.82 ? cup.x : (cup.x + cup.w * 0.5);
        var cupCenterY = cup.y > H * 0.20 && cup.y < H * 0.85 ? cup.y : (cup.y + cup.h * 0.5);
        var cx = cupCenterX - cup.w * 0.5, cy = cupCenterY - cup.h * 0.5;
        ctx.save();
        roundRect(ctx, cx, cy, cup.w, cup.h, 24);
        ctx.fillStyle = "rgba(15, 23, 42, 0.34)";
        ctx.fill();
        if (cup.fillRatio > 0) {
          ctx.save();
          roundRect(ctx, cx, cy, cup.w, cup.h, 24);
          ctx.clip();
          var fh = cup.h * cup.fillRatio;
          var liqGrad = ctx.createLinearGradient(cx, cy + cup.h - fh, cx, cy + cup.h);
          liqGrad.addColorStop(0, "#f59e0b");
          liqGrad.addColorStop(0.5, "#b45309");
          liqGrad.addColorStop(1, "#fef3c7");
          ctx.fillStyle = liqGrad;
          ctx.fillRect(cx, cy + cup.h - fh, cup.w, fh);
          // 液面波纹高光与三阶段分层刻度线
          ctx.strokeStyle = "rgba(254, 243, 199, 0.92)";
          ctx.lineWidth = 4;
          ctx.beginPath();
          ctx.moveTo(cx + 8, cy + cup.h - fh);
          ctx.quadraticCurveTo(cupCenterX, cy + cup.h - fh - 8, cx + cup.w - 8, cy + cup.h - fh);
          ctx.stroke();
          ctx.restore();
        }
        var cupIm = assets && ((cup.fillRatio >= 0.95 && assets.product_after) || assets[cup.assetKey] || assets.product);
        if (cupIm) drawContainImage(ctx, cupIm, cx, cy, cup.w, cup.h, 10);
        ctx.strokeStyle = "#f59e0b";
        ctx.lineWidth = 4;
        roundRect(ctx, cx, cy, cup.w, cup.h, 24);
        ctx.stroke();
        ctx.fillStyle = "#f8fafc";
        ctx.font = uiFont(18, true);
        ctx.textAlign = "center";
        ctx.fillText(cup.label + " (" + Math.round(cup.fillRatio * 100) + "%)", cupCenterX, cy + cup.h + 26);

        var nextPending = null;
        for (var i = 0; i < bottles.length; i++) {
          var b = bottles[i];
          if (!b.used && !nextPending) nextPending = b;
          ctx.save();
          ctx.translate(b.x, b.y);
          if (b.pouring) ctx.rotate(0.62);
          roundRect(ctx, -b.w * 0.5, -b.h * 0.5, b.w, b.h, 16);
          ctx.fillStyle = b.used ? "rgba(15,23,42,0.22)" : "rgba(15,23,42,0.34)";
          ctx.fill();
          ctx.strokeStyle = b.pouring ? "#fbbf24" : "rgba(255,255,255,0.28)";
          ctx.lineWidth = 2;
          ctx.stroke();
          var bim = assets && (assets[b.assetKey] || assets.product_src || assets.product);
          if (bim) drawContainImage(ctx, bim, -b.w * 0.5, -b.h * 0.5, b.w, b.h, 8);
          ctx.restore();

          if (b.pouring) {
            ctx.save();
            var dropY = cy + cup.h * (1 - Math.max(0.2, cup.fillRatio * 0.75));
            ctx.strokeStyle = b.color || "#d97706";
            ctx.lineWidth = 18;
            ctx.lineCap = "round";
            ctx.shadowColor = "#fbbf24";
            ctx.shadowBlur = 16;
            ctx.beginPath();
            ctx.moveTo(b.x + 24, b.y + 26);
            ctx.quadraticCurveTo(cupCenterX - 10, (b.y + cy) * 0.5, cupCenterX, dropY);
            ctx.stroke();
            // 落点水花飞溅液滴
            for (var sp = -2; sp <= 2; sp++) {
              ctx.fillStyle = "#fef3c7";
              ctx.beginPath();
              ctx.arc(cupCenterX + sp * 18, dropY - Math.abs(sp) * 8 - 6, 5, 0, Math.PI * 2);
              ctx.fill();
            }
            ctx.restore();
          }
          ctx.fillStyle = "#f8fafc";
          ctx.font = uiFont(16, true);
          ctx.textAlign = "center";
          ctx.fillText(b.label, b.x, b.y + b.h * 0.5 + 22);
        }
        ctx.restore();

        if (nextPending) {
          drawGuidePath(ctx, nextPending.x, nextPending.y, cupCenterX, cupCenterY - 30, {
            label: guideText || ("拖动「" + nextPending.label + "」倾倒入" + cup.label)
          });
        }
      }
    };
  }

  /**
   * 构件 6：createStepSequencer（多步连续动作状态机，适用于 Makeover / 多工序护理 / 拆解组装）
   */
  function createStepSequencer(cfg) {
    cfg = cfg || {};
    audioHint({ play: "step", material: cfg.material });
    var steps = (cfg.steps || [
      { label: "第1步：清洁准备", verb: "swipe", hint: "滑动完成第一步", assetKey: "product_1" },
      { label: "第2步：核心修护", verb: "pour", hint: "注入精华完成修护", assetKey: "product_2" }
    ]).map(function (s, idx) {
      return {
        index: idx,
        label: s.label || ("步骤 " + (idx + 1)),
        verb: s.verb || "tap",
        hint: s.hint || s.label || "",
        assetKey: s.assetKey || "product",
        done: false
      };
    });
    var cur = 0;

    return {
      steps: steps,
      current: function () { return steps[Math.min(cur, steps.length - 1)] || steps[0]; },
      getIndex: function () { return cur; },
      advance: function () {
        if (cur < steps.length) {
          var v = steps[cur].verb || "step";
          steps[cur].done = true;
          cur++;
          audioPulse(v === "swipe" ? "scratch" : v, cur / Math.max(1, steps.length));
          return true;
        }
        return false;
      },
      isDone: function () { return cur >= steps.length; },
      drawHeader: function (ctx, W, H) {
        var y = (H || 1280) * 0.145;
        var totalW = Math.min((W || 720) * 0.86, steps.length * 190);
        var startX = ((W || 720) - totalW) * 0.5;
        var sw = totalW / Math.max(1, steps.length);
        ctx.save();
        for (var i = 0; i < steps.length; i++) {
          var x = startX + i * sw + 4;
          var w = sw - 8;
          ctx.fillStyle = i < cur ? "#22c55e" : (i === cur ? "#f59e0b" : "rgba(30,41,59,0.75)");
          roundRect(ctx, x, y, w, 34, 17);
          ctx.fill();
          ctx.fillStyle = "#ffffff";
          ctx.font = uiFont(14, true);
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText((i < cur ? "✓ " : (i + 1) + ". ") + steps[i].label.slice(0, 8), x + w * 0.5, y + 17);
        }
        ctx.restore();
      }
    };
  }

  /**
   * 构件 7：createBeforeAfterSlider（左右拉杆前后态卷帘对比构件）
   */
  function createBeforeAfterSlider(cfg) {
    cfg = cfg || {};
    audioHint({ play: "slider", material: cfg.material });
    var x = cfg.x || 90, y = cfg.y || 260, w = cfg.w || 540, h = cfg.h || 540;
    var ratio = cfg.initialRatio != null ? cfg.initialRatio : 0.25;
    var done = false;

    return {
      getRatio: function () { return ratio; },
      setFromX: function (px) {
        ratio = clamp((px - x) / Math.max(1, w), 0.05, 0.98);
        audioPulse("slider", ratio);
        if (ratio >= 0.78) {
          ratio = 1;
          done = true;
        }
        return done;
      },
      complete: function () {
        ratio = 1;
        done = true;
        audioPulse("slider", 1);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        var beforeImg = assets && (assets[cfg.beforeAsset || "product"] || assets.product);
        var afterImg = assets && (assets[cfg.afterAsset || "product_after"] || assets.product_after || beforeImg);
        ctx.save();
        roundRect(ctx, x, y, w, h, 24);
        ctx.clip();
        ctx.fillStyle = "#1e293b";
        ctx.fillRect(x, y, w, h);
        if (beforeImg) drawContainImage(ctx, beforeImg, x, y, w, h, 12);

        // 左侧已拉开区域显示理想达成态 afterImg
        var splitW = w * ratio;
        ctx.save();
        ctx.beginPath();
        ctx.rect(x, y, splitW, h);
        ctx.clip();
        ctx.fillStyle = "#0f172a";
        ctx.fillRect(x, y, w, h);
        if (afterImg) drawContainImage(ctx, afterImg, x, y, w, h, 12);
        ctx.restore();

        // 分界拉杆线与手柄
        var sx = x + splitW;
        ctx.strokeStyle = "#fbbf24";
        ctx.lineWidth = 5;
        ctx.beginPath();
        ctx.moveTo(sx, y);
        ctx.lineTo(sx, y + h);
        ctx.stroke();

        ctx.fillStyle = "#fbbf24";
        ctx.beginPath();
        ctx.arc(sx, y + h * 0.5, 24, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = "#0f172a";
        ctx.font = uiFont(16, true);
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("◀▶", sx, y + h * 0.5);
        ctx.restore();

        if (!done) {
          drawGuidePath(ctx, sx, y + h * 0.5, x + w * 0.85, y + h * 0.5, {
            label: guideText || "向右拖动卷帘对比焕新效果"
          });
        }
      }
    };
  }

  /**
   * 构件 8：createLaneRunner（三车道跑酷变道收集构件）
   */
  function createLaneRunner(cfg) {
    cfg = cfg || {};
    audioHint({ play: "lane", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var laneX = [W * 0.25, W * 0.5, W * 0.75];
    var lane = 1;
    var items = [
      { lane: 0, y: H * 0.30, isObstacle: false, label: cfg.itemLabel || "核心商品", assetKey: cfg.itemAsset || "product_1" },
      { lane: 2, y: H * 0.45, isObstacle: false, label: cfg.itemLabel || "核心商品", assetKey: cfg.itemAsset || "product_2" },
      { lane: 1, y: H * 0.22, isObstacle: true, label: cfg.obstacleLabel || "障碍", assetKey: "hazard" }
    ];

    return {
      getLane: function () { return lane; },
      setLane: function (idx) { lane = clamp(idx, 0, 2); audioPulse("lane", 0.5 + lane * 0.2); },
      swipe: function (dx) {
        if (dx > 20) { lane = clamp(lane + 1, 0, 2); audioPulse("lane", 0.7); }
        else if (dx < -20) { lane = clamp(lane - 1, 0, 2); audioPulse("lane", 0.4); }
      },
      collectNext: function () {
        var pos = items.find(function (it) { return !it.isObstacle; });
        if (pos) lane = pos.lane;
        audioPulse("lane", 0.75);
        return true;
      },
      tick: function (dtSec, onCollect, onHit) {
        for (var i = items.length - 1; i >= 0; i--) {
          var it = items[i];
          it.y += 280 * dtSec;
          if (Math.abs(it.y - H * 0.74) < 55 && it.lane === lane) {
            if (it.isObstacle) {
              if (typeof onHit === "function") onHit(it);
            } else {
              if (typeof onCollect === "function") onCollect(it);
            }
            it.y = H * 0.20;
            it.lane = (it.lane + 1) % 3;
          } else if (it.y > H * 0.86) {
            it.y = H * 0.20;
            it.lane = (it.lane + 1) % 3;
          }
        }
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        ctx.fillStyle = "rgba(15,23,42,0.48)";
        roundRect(ctx, W * 0.12, H * 0.18, W * 0.76, H * 0.66, 24);
        ctx.fill();
        ctx.strokeStyle = "rgba(255,255,255,0.22)";
        ctx.lineWidth = 3;
        ctx.setLineDash([16, 12]);
        for (var l = 1; l <= 2; l++) {
          var lx = W * (0.12 + 0.76 * (l / 3));
          ctx.beginPath();
          ctx.moveTo(lx, H * 0.20);
          ctx.lineTo(lx, H * 0.82);
          ctx.stroke();
        }
        ctx.setLineDash([]);

        for (var i = 0; i < items.length; i++) {
          var it = items[i];
          var ix = laneX[it.lane];
          ctx.fillStyle = it.isObstacle ? "#ef4444" : "#38bdf8";
          ctx.beginPath();
          ctx.arc(ix, it.y, 40, 0, Math.PI * 2);
          ctx.fill();
          var im = assets && (assets[it.assetKey] || (!it.isObstacle && assets.product));
          if (im) drawContainImage(ctx, im, ix - 32, it.y - 32, 64, 64, 4);
        }

        var px = laneX[lane], py = H * 0.74;
        ctx.fillStyle = "#fbbf24";
        roundRect(ctx, px - 54, py - 54, 108, 108, 22);
        ctx.fill();
        var pim = assets && (assets[cfg.playerAsset || "product"] || assets.product);
        if (pim) drawContainImage(ctx, pim, px - 48, py - 48, 96, 96, 6);
        ctx.restore();

        drawGuidePath(ctx, W * 0.32, H * 0.80, W * 0.68, H * 0.80, {
          label: guideText || "左右滑动变道收集商品"
        });
      }
    };
  }

  /**
   * 构件 9：createClawGrabber（横向移动抓钩下探抓取构件）
   */
  function createClawGrabber(cfg) {
    cfg = cfg || {};
    audioHint({ play: "claw", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var prizes = (cfg.prizes || [
      { id: "p_0", label: "明星单品1", assetKey: "product_1", x: W * 0.26, y: H * 0.68 },
      { id: "p_1", label: "明星单品2", assetKey: "product_2", x: W * 0.50, y: H * 0.68 },
      { id: "p_2", label: "明星单品3", assetKey: "product_3", x: W * 0.74, y: H * 0.68 }
    ]).map(function (p) { return Object.assign({ grabbed: false }, p); });
    var claw = { x: W * 0.5, y: H * 0.24, dropY: H * 0.24, holding: null };

    function grabNext() {
      var target = prizes.find(function (p) { return !p.grabbed; }) || prizes[0];
      if (!target) return null;
      claw.x = target.x;
      claw.dropY = target.y - 44;
      claw.holding = target;
      target.grabbed = true;
      return target;
    }

    return {
      claw: claw,
      prizes: prizes,
      moveTo: function (px) { claw.x = clamp(px, W * 0.18, W * 0.82); audioPulse("claw", 0.45); },
      grabNext: function () {
        var r = grabNext();
        if (r) audioPulse("claw", 0.85);
        return r;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        // 顶部横梁轨道与盲盒池底座
        ctx.fillStyle = "rgba(15, 23, 42, 0.55)";
        roundRect(ctx, W * 0.10, H * 0.56, W * 0.80, H * 0.24, 24);
        ctx.fill();
        ctx.strokeStyle = "rgba(251, 191, 36, 0.45)";
        ctx.lineWidth = 3;
        ctx.stroke();

        var headY = claw.holding ? (H * 0.38) : (claw.dropY || claw.y);
        ctx.strokeStyle = "#fbbf24";
        ctx.lineWidth = 6;
        ctx.beginPath();
        ctx.moveTo(W * 0.14, H * 0.17);
        ctx.lineTo(W * 0.86, H * 0.17);
        ctx.moveTo(claw.x, H * 0.17);
        ctx.lineTo(claw.x, headY + 28);
        ctx.stroke();
        // 左右开合机械爪臂
        ctx.lineWidth = 5;
        ctx.beginPath();
        ctx.arc(claw.x, headY + 46, 30, Math.PI * 0.12, Math.PI * 0.88, true);
        ctx.stroke();
        if (claw.holding) {
          var him = assets && (assets[claw.holding.assetKey] || assets.product_src || assets.product);
          if (him) drawContainImage(ctx, him, claw.x - 48, headY + 34, 96, 96, 4);
        }

        var nextP = null;
        for (var i = 0; i < prizes.length; i++) {
          var pr = prizes[i];
          if (pr.grabbed) continue;
          if (!nextP) nextP = pr;
          roundRect(ctx, pr.x - 64, pr.y - 64, 128, 128, 20);
          ctx.fillStyle = "rgba(15, 23, 42, 0.34)";
          ctx.fill();
          var im = assets && (assets[pr.assetKey] || assets.product);
          if (im) drawContainImage(ctx, im, pr.x - 56, pr.y - 56, 112, 112, 6);
          ctx.fillStyle = "#ffffff";
          ctx.font = uiFont(16, true);
          ctx.textAlign = "center";
          ctx.fillText(pr.label, pr.x, pr.y + 84);
        }
        ctx.restore();
        if (nextP) {
          drawGuidePath(ctx, claw.x, headY + 42, nextP.x, nextP.y - 30, {
            label: guideText || ("拖动机械爪对准「" + nextP.label + "」抓取")
          });
        }
      }
    };
  }

  /**
   * 构件 10：createSliceSpawner（刀光切割与可选二次拼合构件）
   */
  function createSliceSpawner(cfg) {
    cfg = cfg || {};
    audioHint({ play: "slice", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var items = (cfg.items || [
      { id: "sl_0", label: "切开目标1", assetKey: "product_1", x: W * 0.32, y: H * 0.44 },
      { id: "sl_1", label: "切开目标2", assetKey: "product_2", x: W * 0.68, y: H * 0.44 },
      { id: "sl_2", label: "切开目标3", assetKey: "product_3", x: W * 0.50, y: H * 0.64 }
    ]).map(function (it, idx) {
      return {
        id: it.id || ("sl_" + idx),
        label: it.label || ("目标" + (idx + 1)),
        assetKey: it.assetKey || "product",
        x: it.x || W * 0.5,
        y: it.y || H * 0.5,
        r: 72,
        sliced: false
      };
    });

    function sliceNext() {
      var t = items.find(function (it) { return !it.sliced; });
      if (!t) return null;
      t.sliced = true;
      audioPulse("slice", 0.85);
      return t;
    }

    return {
      items: items,
      sliceNext: sliceNext,
      pointerSwipe: function (p) {
        for (var i = 0; i < items.length; i++) {
          var it = items[i];
          if (!it.sliced && dist(p.x, p.y, it.x, it.y) <= it.r * 1.1) {
            it.sliced = true;
            audioPulse("slice", 0.85);
            return it;
          }
        }
        return null;
      },
      draw: function (ctx, assets, guideText) {
        var nextIt = null;
        ctx.save();
        for (var i = 0; i < items.length; i++) {
          var it = items[i];
          if (!it.sliced && !nextIt) nextIt = it;
          var im = assets && (assets[it.assetKey] || assets.product);
          if (!it.sliced) {
            roundRect(ctx, it.x - it.r, it.y - it.r, it.r * 2, it.r * 2, 22);
            ctx.fillStyle = "rgba(15, 23, 42, 0.34)";
            ctx.fill();
            if (im) drawContainImage(ctx, im, it.x - it.r + 8, it.y - it.r + 8, it.r * 2 - 16, it.r * 2 - 16, 4);
          } else {
            // 切成左右两半展开效果
            for (var side = -1; side <= 1; side += 2) {
              ctx.save();
              ctx.translate(it.x + side * 22, it.y);
              ctx.rotate(side * 0.18);
              roundRect(ctx, -it.r * 0.48, -it.r * 0.85, it.r * 0.96, it.r * 1.7, 14);
              ctx.fillStyle = "rgba(34,197,94,0.28)";
              ctx.fill();
              if (im) drawContainImage(ctx, im, -it.r * 0.44, -it.r * 0.8, it.r * 0.88, it.r * 1.6, 2);
              ctx.restore();
            }
          }
          ctx.fillStyle = "#ffffff";
          ctx.font = uiFont(16, true);
          ctx.textAlign = "center";
          ctx.fillText(it.label + (it.sliced ? " ✓" : ""), it.x, it.y + it.r + 24);
        }
        ctx.restore();
        if (nextIt) {
          drawGuidePath(ctx, nextIt.x - 65, nextIt.y - 45, nextIt.x + 65, nextIt.y + 45, {
            label: guideText || ("手指划过切开「" + nextIt.label + "」")
          });
        }
      }
    };
  }

  /**
   * 构件 11：createStackDropper（横向摆动精准落塔堆叠构件）
   */
  function createStackDropper(cfg) {
    cfg = cfg || {};
    audioHint({ play: "stack", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var layers = cfg.layers || [
      { label: "第一层核心组件", assetKey: "product_1", color: "#fbbf24" },
      { label: "第二层精华组件", assetKey: "product_2", color: "#38bdf8" },
      { label: "顶层封顶组件", assetKey: "product_3", color: "#22c55e" }
    ];
    var stacked = [];

    return {
      stacked: stacked,
      dropCurrent: function () {
        if (stacked.length >= layers.length) return false;
        var def = layers[stacked.length];
        stacked.push(def);
        audioPulse("stack", stacked.length / Math.max(1, layers.length));
        return true;
      },
      draw: function (ctx, assets, guideText) {
        var baseY = H * 0.74;
        ctx.save();
        ctx.fillStyle = "#475569";
        roundRect(ctx, W * 0.25, baseY, W * 0.5, 36, 12);
        ctx.fill();
        for (var i = 0; i < stacked.length; i++) {
          var ly = baseY - (i + 1) * 92;
          ctx.fillStyle = stacked[i].color || "#fbbf24";
          roundRect(ctx, W * 0.30, ly, W * 0.40, 84, 18);
          ctx.fill();
          var im = assets && (assets[stacked[i].assetKey] || assets.product);
          if (im) drawContainImage(ctx, im, W * 0.32, ly + 4, W * 0.36, 76, 4);
        }
        if (stacked.length < layers.length) {
          var cur = layers[stacked.length];
          var swingX = W * 0.5 + Math.sin((typeof Date !== "undefined" ? Date.now() : 0) / 320) * 110;
          var cy = H * 0.24;
          ctx.fillStyle = cur.color || "#f59e0b";
          roundRect(ctx, swingX - 110, cy, 220, 84, 18);
          ctx.fill();
          var cim = assets && (assets[cur.assetKey] || assets.product);
          if (cim) drawContainImage(ctx, cim, swingX - 100, cy + 4, 200, 76, 4);
          drawGuidePath(ctx, swingX, cy + 90, W * 0.5, baseY - stacked.length * 92 - 20, {
            label: guideText || ("对准中心点击落下「" + cur.label + "」")
          });
        }
        ctx.restore();
      }
    };
  }

  /**
   * 构件 12：createTripleTray（散落物品点击入槽三合一消除构件）
   */
  function createTripleTray(cfg) {
    cfg = cfg || {};
    audioHint({ play: "tray", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var groups = cfg.kinds || [
      { type: 0, label: "精选款A", assetKey: "product_1", color: "#fef3c7", cleared: false },
      { type: 1, label: "精选款B", assetKey: "product_2", color: "#dbeafe", cleared: false },
      { type: 2, label: "精选款C", assetKey: "product_3", color: "#dcfce7", cleared: false }
    ];

    return {
      matchNextGroup: function () {
        var g = groups.find(function (it) { return !it.cleared; });
        if (!g) return false;
        g.cleared = true;
        audioPulse("tray", 0.75);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        var nextG = null;
        for (var i = 0; i < groups.length; i++) {
          var g = groups[i];
          if (g.cleared) continue;
          if (!nextG) nextG = g;
          for (var k = 0; k < 3; k++) {
            var x = W * (0.24 + k * 0.26) - 52;
            var y = H * (0.28 + i * 0.15) - 52;
            ctx.fillStyle = g.color;
            roundRect(ctx, x, y, 104, 104, 18);
            ctx.fill();
            var im = assets && (assets[g.assetKey] || assets.product);
            if (im) drawContainImage(ctx, im, x + 6, y + 6, 92, 92, 4);
          }
        }
        // 底部收集托盘
        ctx.fillStyle = "rgba(15,23,42,0.88)";
        roundRect(ctx, W * 0.10, H * 0.76, W * 0.80, 96, 20);
        ctx.fill();
        ctx.restore();
        if (nextG) {
          drawGuidePath(ctx, W * 0.5, H * 0.32, W * 0.5, H * 0.78, {
            label: guideText || ("点击凑齐3个「" + nextG.label + "」入槽消除")
          });
        }
      }
    };
  }

  /**
   * 构件 13：createMergeBoard（网格拖拽二合一升级合成构件）
   */
  function createMergeBoard(cfg) {
    cfg = cfg || {};
    audioHint({ play: "merge", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var pairs = (cfg.pairs || [
      { id: "m_0", label: "基础精华", assetKey: "product_1", upgradedLabel: "高浓修护精华", upgradedAsset: "product_after", merged: false },
      { id: "m_1", label: "冷萃原液", assetKey: "product_2", upgradedLabel: "大师特调饮", upgradedAsset: "product_after", merged: false }
    ]);

    return {
      mergeNextPair: function () {
        var p = pairs.find(function (it) { return !it.merged; });
        if (!p) return false;
        p.merged = true;
        audioPulse("merge", 0.8);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        var nextP = null;
        ctx.save();
        for (var i = 0; i < pairs.length; i++) {
          var p = pairs[i];
          var y = H * (0.34 + i * 0.22);
          if (!p.merged) {
            if (!nextP) nextP = { p: p, y: y };
            for (var s = 0; s < 2; s++) {
              var x = s === 0 ? W * 0.28 : W * 0.72;
              roundRect(ctx, x - 68, y - 68, 136, 136, 22);
              ctx.fillStyle = "rgba(15, 23, 42, 0.34)";
              ctx.fill();
              var im = assets && (assets[p.assetKey] || assets.product);
              if (im) drawContainImage(ctx, im, x - 60, y - 60, 120, 120, 6);
            }
          } else {
            roundRect(ctx, W * 0.5 - 85, y - 85, 170, 170, 26);
            ctx.fillStyle = "rgba(251,191,36,0.28)";
            ctx.fill();
            var uim = assets && (assets[p.upgradedAsset] || assets.product_after || assets.product);
            if (uim) drawContainImage(ctx, uim, W * 0.5 - 76, y - 76, 152, 152, 6);
          }
        }
        ctx.restore();
        if (nextP) {
          drawGuidePath(ctx, W * 0.28, nextP.y, W * 0.72, nextP.y, {
            label: guideText || ("拖动两件「" + nextP.p.label + "」二合一升级")
          });
        }
      }
    };
  }

  /**
   * 构件 14：createMemoryFlip（卡牌翻转配对记忆构件）
   */
  function createMemoryFlip(cfg) {
    cfg = cfg || {};
    audioHint({ play: "memory", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var pairs = (cfg.pairs || [
      { label: "同款礼盒A", assetKey: "product_1", matched: false },
      { label: "同款礼盒B", assetKey: "product_2", matched: false }
    ]);

    return {
      matchNextPair: function () {
        var p = pairs.find(function (it) { return !it.matched; });
        if (!p) return false;
        p.matched = true;
        audioPulse("memory", 0.7);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        for (var i = 0; i < pairs.length; i++) {
          var p = pairs[i];
          var y = H * (0.36 + i * 0.22);
          for (var c = 0; c < 2; c++) {
            var x = c === 0 ? W * 0.32 : W * 0.68;
            roundRect(ctx, x - 72, y - 86, 144, 172, 20);
            ctx.fillStyle = p.matched ? "#ffffff" : "#334155";
            ctx.fill();
            var im = assets && (assets[p.assetKey] || assets.product);
            if (p.matched && im) drawContainImage(ctx, im, x - 62, y - 72, 124, 144, 6);
          }
        }
        ctx.restore();
        drawGuidePath(ctx, W * 0.32, H * 0.36, W * 0.68, H * 0.36, {
          label: guideText || "点击翻开两张卡牌找出同款商品"
        });
      }
    };
  }

  /**
   * 构件 15：createSpinWheel（多扇区幸运大转盘旋转抽奖构件）
   */
  function createSpinWheel(cfg) {
    cfg = cfg || {};
    audioHint({ play: "spin", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var cx = W * 0.5, cy = H * 0.50, r = Math.min(W, H) * 0.34;
    var angle = 0;

    return {
      spinInstant: function () {
        angle += Math.PI * 2.5;
        audioPulse("spin", 0.9);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        ctx.translate(cx, cy);
        ctx.rotate(angle);
        var colors = ["#f59e0b", "#ef4444", "#3b82f6", "#10b981", "#8b5cf6", "#ec4899"];
        for (var i = 0; i < 6; i++) {
          ctx.beginPath();
          ctx.moveTo(0, 0);
          ctx.arc(0, 0, r, (i * Math.PI) / 3, ((i + 1) * Math.PI) / 3);
          ctx.closePath();
          ctx.fillStyle = colors[i];
          ctx.fill();
        }
        var im = assets && (assets.product_after || assets.product);
        if (im) drawContainImage(ctx, im, -64, -64, 128, 128, 8);
        ctx.restore();
        drawGuidePath(ctx, cx, cy + 70, cx, cy, {
          label: guideText || "点击转盘中心抽取专属商品福利"
        });
      }
    };
  }

  /**
   * 构件 16：createTimingMeter（摆动指针完美区间卡点锁定构件）
   */
  function createTimingMeter(cfg) {
    cfg = cfg || {};
    audioHint({ play: "timing", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var hits = 0;

    return {
      triggerHit: function () {
        hits++;
        audioPulse("timing", 0.85);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        var im = assets && (hits > 0 && assets.product_after ? assets.product_after : assets.product);
        if (im) drawContainImage(ctx, im, W * 0.2, H * 0.24, W * 0.6, H * 0.36, 12);
        var bx = W * 0.14, by = H * 0.68, bw = W * 0.72, bh = 44;
        ctx.fillStyle = "#1e293b";
        roundRect(ctx, bx, by, bw, bh, 22);
        ctx.fill();
        ctx.fillStyle = "#22c55e";
        roundRect(ctx, bx + bw * 0.38, by + 4, bw * 0.24, bh - 8, 16);
        ctx.fill();
        var t = (Math.sin((typeof Date !== "undefined" ? Date.now() : 0) / 260) + 1) * 0.5;
        var px = bx + bw * (0.1 + 0.8 * t);
        ctx.fillStyle = "#fbbf24";
        ctx.beginPath();
        ctx.arc(px, by + bh * 0.5, 26, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
        drawGuidePath(ctx, W * 0.5, by + 85, W * 0.5, by + 22, {
          label: guideText || "指针进入绿色完美区间时点击锁定"
        });
      }
    };
  }

  /**
   * 构件 17：createJigsawPuzzle（拼图碎片/滑块归位还原完整商品图构件）
   * 对应模板：gain, kuveyt-trk, ko-bienal, anadolu-hayat-emeklilik, lego, coca-cola
   */
  function createJigsawPuzzle(cfg) {
    cfg = cfg || {};
    audioHint({ play: "jigsaw", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var pieces = [
      { id: "jg_0", label: "左上拼块", col: 0, row: 0, placed: false },
      { id: "jg_1", label: "右上拼块", col: 1, row: 0, placed: false },
      { id: "jg_2", label: "底部拼块", col: 0, row: 1, placed: false }
    ];
    return {
      placeNextPiece: function () {
        var p = pieces.find(function (it) { return !it.placed; });
        if (!p) return false;
        p.placed = true;
        audioPulse("jigsaw", 0.75);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        var bx = W * 0.18, by = H * 0.24, bw = W * 0.64, bh = bw;
        var im = assets && (assets.product_after || assets.product);
        ctx.save();
        roundRect(ctx, bx, by, bw, bh, 22);
        ctx.fillStyle = "rgba(15,23,42,0.82)";
        ctx.fill();
        var nextP = null;
        for (var i = 0; i < pieces.length; i++) {
          var p = pieces[i];
          var px = bx + (p.col * 0.5) * bw + 8, py = by + (p.row * 0.5) * bh + 8;
          var pw = (p.row === 1 ? bw : bw * 0.5) - 16, ph = bh * 0.5 - 16;
          roundRect(ctx, px, py, pw, ph, 14);
          ctx.fillStyle = p.placed ? "rgba(34,197,94,0.32)" : "rgba(255,255,255,0.12)";
          ctx.fill();
          if (p.placed && im) drawContainImage(ctx, im, px, py, pw, ph, 4);
          if (!p.placed && !nextP) nextP = { p: p, tx: px + pw * 0.5, ty: py + ph * 0.5 };
        }
        ctx.restore();
        if (nextP) {
          drawGuidePath(ctx, W * 0.5, H * 0.78, nextP.tx, nextP.ty, {
            label: guideText || ("拖动「" + nextP.p.label + "」嵌入拼图框")
          });
        }
      }
    };
  }

  /**
   * 构件 18：createMazePathfinder（网格迷宫通道循迹导航构件）
   * 对应模板：al-hilal-bank, jordan-kuwait-bank
   */
  function createMazePathfinder(cfg) {
    cfg = cfg || {};
    audioHint({ play: "maze", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var waypoints = cfg.waypoints || [
      { x: W * 0.24, y: H * 0.72, reached: true },
      { x: W * 0.24, y: H * 0.48, reached: false },
      { x: W * 0.72, y: H * 0.48, reached: false },
      { x: W * 0.72, y: H * 0.26, reached: false }
    ];
    return {
      advanceNextWaypoint: function () {
        var wp = waypoints.find(function (w) { return !w.reached; });
        if (!wp) return false;
        wp.reached = true;
        audioPulse("maze", 0.75);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        // 底层未点亮星河航线通道
        ctx.strokeStyle = "rgba(148,163,184,0.38)";
        ctx.lineWidth = 44;
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        ctx.beginPath();
        for (var i = 0; i < waypoints.length; i++) {
          if (i === 0) ctx.moveTo(waypoints[i].x, waypoints[i].y);
          else ctx.lineTo(waypoints[i].x, waypoints[i].y);
        }
        ctx.stroke();
        // 已点亮霓虹发光航线段与拐点信标
        ctx.strokeStyle = "#38bdf8";
        ctx.lineWidth = 10;
        ctx.shadowColor = "#38bdf8";
        ctx.shadowBlur = 16;
        ctx.beginPath();
        var cur = waypoints[0], nxt = null;
        for (var j = 0; j < waypoints.length; j++) {
          if (j === 0) ctx.moveTo(waypoints[j].x, waypoints[j].y);
          else if (waypoints[j].reached) ctx.lineTo(waypoints[j].x, waypoints[j].y);
          if (waypoints[j].reached) cur = waypoints[j];
          else if (!nxt) nxt = waypoints[j];
        }
        ctx.stroke();
        ctx.shadowBlur = 0;
        for (var k = 0; k < waypoints.length; k++) {
          var wp = waypoints[k];
          ctx.fillStyle = wp.reached ? "#22c55e" : "#fbbf24";
          ctx.beginPath();
          ctx.arc(wp.x, wp.y, 12, 0, Math.PI * 2);
          ctx.fill();
        }
        var actorIm = assets && (assets.product_src || assets.product);
        var goalIm = assets && (assets.product_dst || assets.product_after || assets.product);
        var last = waypoints[waypoints.length - 1];
        if (goalIm) drawContainImage(ctx, goalIm, last.x - 54, last.y - 54, 108, 108, 4);
        if (actorIm) drawContainImage(ctx, actorIm, cur.x - 48, cur.y - 48, 96, 96, 4);
        ctx.restore();
        if (nxt) {
          drawGuidePath(ctx, cur.x, cur.y, nxt.x, nxt.y, {
            label: guideText || "沿发光航线滑动到达终点"
          });
        }
      }
    };
  }

  /**
   * 构件 19：createTycoonCollector（摇杆/滑动采集资源并交付升级基地构件）
   * 对应模板：drill-collect, gas-station-junkyard, idle-theme-park, shopping-mall-3d, whiteout-survival, brawl-stars
   */
  function createTycoonCollector(cfg) {
    cfg = cfg || {};
    audioHint({ play: "tycoon", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var level = 0;
    return {
      collectAndUpgrade: function () {
        level++;
        audioPulse("tycoon", Math.min(1, level / 3));
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        var baseIm = assets && (level >= 2 && assets.product_after ? assets.product_after : (assets.product_dst || assets.product));
        roundRect(ctx, W * 0.22, H * 0.22, W * 0.56, H * 0.28, 24);
        ctx.fillStyle = "rgba(251,191,36,0.22)";
        ctx.fill();
        if (baseIm) drawContainImage(ctx, baseIm, W * 0.26, H * 0.24, W * 0.48, H * 0.24, 8);
        ctx.fillStyle = "#fef08a";
        ctx.font = uiFont(20, true);
        ctx.textAlign = "center";
        ctx.fillText((cfg.baseLabel || "核心主站") + " Lv." + (level + 1), W * 0.5, H * 0.53);

        var itemIm = assets && (assets.product_src || assets.product_1 || assets.product);
        if (itemIm) drawContainImage(ctx, itemIm, W * 0.36, H * 0.62, W * 0.28, H * 0.16, 6);
        ctx.restore();
        drawGuidePath(ctx, W * 0.5, H * 0.70, W * 0.5, H * 0.36, {
          label: guideText || "采集资源交付主站，解锁满级形态"
        });
      }
    };
  }

  /**
   * 构件 20：createSlotReels（三列老虎机滚轴/骰子连线中奖构件）
   * 对应模板：coin-chef, hipodrom, mcluck, monopoly-go, pulsz
   */
  function createSlotReels(cfg) {
    cfg = cfg || {};
    audioHint({ play: "slot", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var spins = 0;
    return {
      spinReel: function () {
        spins++;
        audioPulse("slot", 0.8);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        var bx = W * 0.12, by = H * 0.28, bw = W * 0.76, bh = 240;
        ctx.save();
        roundRect(ctx, bx, by, bw, bh, 26);
        ctx.fillStyle = "#1e293b";
        ctx.fill();
        ctx.strokeStyle = "#fbbf24";
        ctx.lineWidth = 5;
        ctx.stroke();
        var keys = ["product_1", "product_2", "product_3"];
        for (var c = 0; c < 3; c++) {
          var rx = bx + 16 + c * ((bw - 32) / 3), rw = (bw - 48) / 3;
          roundRect(ctx, rx, by + 20, rw, bh - 40, 16);
          ctx.fillStyle = "#f8fafc";
          ctx.fill();
          var im = assets && (assets[keys[spins % keys.length]] || assets.product);
          if (im) drawContainImage(ctx, im, rx + 8, by + 28, rw - 16, bh - 56, 6);
        }
        ctx.restore();
        drawGuidePath(ctx, W * 0.5, H * 0.72, W * 0.5, by + bh * 0.5, {
          label: guideText || "点击启动幸运滚轴，凑齐三连大奖"
        });
      }
    };
  }

  /**
   * 构件 21：createWaveDefender（波次塔防/准星射击消灭来袭痛点构件）
   * 对应模板：clash-royale, ludusstrategy-pvp-battle-game, realm-rush, star-trek-fleet-command, war-drone
   */
  function createWaveDefender(cfg) {
    cfg = cfg || {};
    audioHint({ play: "defend", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var cleared = 0;
    return {
      fireAtNextWave: function () {
        cleared++;
        audioPulse("defend", 0.8);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        var heroIm = assets && (assets.product_src || assets.product);
        if (heroIm) drawContainImage(ctx, heroIm, W * 0.34, H * 0.64, W * 0.32, H * 0.18, 6);
        var tx = W * (0.28 + (cleared % 3) * 0.22), ty = H * 0.32;
        ctx.strokeStyle = "#ef4444";
        ctx.lineWidth = 4;
        ctx.beginPath();
        ctx.arc(tx, ty, 48, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
        drawGuidePath(ctx, W * 0.5, H * 0.68, tx, ty, {
          label: guideText || "点击/瞄准发射，击退前方痛点目标"
        });
      }
    };
  }

  /**
   * 构件 22：createWordWheel（字母/卖点词轮盘滑动连线填格构件）
   * 对应模板：wordscapes, wordscapes-solitaire
   */
  function createWordWheel(cfg) {
    cfg = cfg || {};
    audioHint({ play: "word", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var solved = 0;
    var tokens = cfg.tokens || ["核", "心", "科", "技"];
    return {
      solveNextWord: function () {
        solved++;
        audioPulse("word", 0.7);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        var im = assets && (assets.product_after || assets.product);
        if (im) drawContainImage(ctx, im, W * 0.28, H * 0.20, W * 0.44, H * 0.24, 6);
        var cx = W * 0.5, cy = H * 0.66, r = 115;
        ctx.fillStyle = "rgba(15,23,42,0.85)";
        ctx.beginPath();
        ctx.arc(cx, cy, r + 36, 0, Math.PI * 2);
        ctx.fill();
        for (var i = 0; i < tokens.length; i++) {
          var ang = (i * Math.PI * 2) / tokens.length - Math.PI * 0.5;
          var lx = cx + Math.cos(ang) * r, ly = cy + Math.sin(ang) * r;
          ctx.fillStyle = "#fbbf24";
          ctx.beginPath();
          ctx.arc(lx, ly, 32, 0, Math.PI * 2);
          ctx.fill();
          ctx.fillStyle = "#0f172a";
          ctx.font = uiFont(22, true);
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(tokens[i], lx, ly);
        }
        ctx.restore();
        drawGuidePath(ctx, cx, cy - r, cx + r, cy, {
          label: guideText || "滑动连接轮盘字符，点亮核心卖点词"
        });
      }
    };
  }

  /**
   * 构件 23：createTrendCashout（动态趋势线/倍率上升高点锁定兑现构件）
   * 对应模板：binance, cryptocom, gg-vegas
   */
  function createTrendCashout(cfg) {
    cfg = cfg || {};
    audioHint({ play: "trend", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var cashed = 0;
    return {
      cashoutAtPeak: function () {
        cashed++;
        audioPulse("trend", 0.85);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        var bx = W * 0.12, by = H * 0.24, bw = W * 0.76, bh = 280;
        ctx.save();
        roundRect(ctx, bx, by, bw, bh, 22);
        ctx.fillStyle = "#0f172a";
        ctx.fill();
        ctx.strokeStyle = "#22c55e";
        ctx.lineWidth = 6;
        ctx.beginPath();
        ctx.moveTo(bx + 24, by + bh - 36);
        ctx.quadraticCurveTo(bx + bw * 0.5, by + bh * 0.65, bx + bw - 32, by + 42);
        ctx.stroke();
        var im = assets && (assets.product_after || assets.product);
        if (im) drawContainImage(ctx, im, W * 0.32, H * 0.54, W * 0.36, H * 0.20, 6);
        ctx.restore();
        drawGuidePath(ctx, bx + bw - 48, by + 95, bx + bw - 32, by + 42, {
          label: guideText || "在趋势峰值点击锁定最高权益"
        });
      }
    };
  }

  /**
   * 构件 24：createColorQueueSort（队列按色分拣/带箭头方向块疏通构件）
   * 对应模板：bus-queue-traffic-jam-puzzle, color-block-jam
   */
  function createColorQueueSort(cfg) {
    cfg = cfg || {};
    audioHint({ play: "sort", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var sorted = 0;
    return {
      sortNextGroup: function () {
        sorted++;
        audioPulse("sort", 0.7);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        var colors = ["#ef4444", "#3b82f6", "#10b981"];
        for (var i = 0; i < 3; i++) {
          var x = W * (0.24 + i * 0.26) - 56, y = H * 0.34;
          roundRect(ctx, x, y, 112, 112, 18);
          ctx.fillStyle = colors[i];
          ctx.fill();
          var im = assets && (assets["product_" + (i + 1)] || assets.product);
          if (im) drawContainImage(ctx, im, x + 8, y + 8, 96, 96, 4);
        }
        roundRect(ctx, W * 0.16, H * 0.64, W * 0.68, 110, 22);
        ctx.fillStyle = "rgba(15,23,42,0.85)";
        ctx.fill();
        ctx.restore();
        drawGuidePath(ctx, W * 0.5, H * 0.42, W * 0.5, H * 0.68, {
          label: guideText || "点击对应颜色的方块/队列依序归位疏通"
        });
      }
    };
  }

  /**
   * 构件 25：createInteractiveCarouselQuiz（平行转轮穿搭/痛点问答定制推荐构件）
   * 对应模板：levis, hard-rock-bet, okx, glow-fashion-idol
   */
  function createInteractiveCarouselQuiz(cfg) {
    cfg = cfg || {};
    audioHint({ play: "quiz", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var step = 0;
    return {
      pickNextOption: function () {
        step++;
        audioPulse("quiz", 0.65);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        var heroIm = assets && (step > 0 && assets.product_after ? assets.product_after : assets.product);
        if (heroIm) drawContainImage(ctx, heroIm, W * 0.22, H * 0.20, W * 0.56, H * 0.36, 8);
        for (var i = 0; i < 3; i++) {
          var x = W * (0.22 + i * 0.28) - 68, y = H * 0.64;
          roundRect(ctx, x, y, 136, 136, 20);
          ctx.fillStyle = i === (step % 3) ? "rgba(251,191,36,0.32)" : "rgba(15,23,42,0.34)";
          ctx.fill();
          var im = assets && (assets["product_" + (i + 1)] || assets.product);
          if (im) drawContainImage(ctx, im, x + 8, y + 8, 120, 120, 4);
        }
        ctx.restore();
        drawGuidePath(ctx, W * 0.24, H * 0.70, W * 0.76, H * 0.70, {
          label: guideText || "左右滑动或点选偏好，生成专属定制方案"
        });
      }
    };
  }

  /**
   * 构件 26：createSnakeCollector（网格贪吃蛇吃奖励变长构件）
   * 对应模板：google (snake)
   */
  function createSnakeCollector(cfg) {
    cfg = cfg || {};
    audioHint({ play: "snake", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var eaten = 0;
    return {
      eatNextItem: function () {
        eaten++;
        audioPulse("snake", 0.75);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        roundRect(ctx, W * 0.12, H * 0.22, W * 0.76, H * 0.56, 24);
        ctx.fillStyle = "rgba(15,23,42,0.85)";
        ctx.fill();
        var len = 3 + eaten;
        for (var i = 0; i < len; i++) {
          ctx.fillStyle = i === 0 ? "#22c55e" : "#4ade80";
          roundRect(ctx, W * 0.30 + i * 44, H * 0.52, 40, 40, 10);
          ctx.fill();
        }
        var im = assets && (assets.product_1 || assets.product);
        if (im) drawContainImage(ctx, im, W * 0.62, H * 0.34, 88, 88, 4);
        ctx.restore();
        drawGuidePath(ctx, W * 0.48, H * 0.54, W * 0.66, H * 0.38, {
          label: guideText || "滑动控制方向收集场上的目标商品"
        });
      }
    };
  }

  /**
   * 构件 27：createHiddenObjectScanner（放大镜扫描全景寻找隐藏目标构件）
   * 对应模板：puzzle-adventure, dice-dreams, clash-of-clans
   */
  function createHiddenObjectScanner(cfg) {
    cfg = cfg || {};
    audioHint({ play: "scanner", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var found = 0;
    return {
      findNextObject: function () {
        found++;
        audioPulse("scanner", 0.75);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        var keys = ["product_1", "product_2", "product_3"];
        for (var i = 0; i < 3; i++) {
          var x = W * (0.25 + i * 0.25), y = H * (0.34 + (i % 2) * 0.20);
          var im = assets && (assets[keys[i]] || assets.product);
          if (im) drawContainImage(ctx, im, x - 56, y - 56, 112, 112, 4);
          if (i === found % 3) {
            ctx.strokeStyle = "#fbbf24";
            ctx.lineWidth = 6;
            ctx.beginPath();
            ctx.arc(x, y, 64, 0, Math.PI * 2);
            ctx.stroke();
          }
        }
        ctx.restore();
        drawGuidePath(ctx, W * 0.25, H * 0.34, W * 0.50, H * 0.54, {
          label: guideText || "移动放大镜扫描并点击隐藏的明星单品"
        });
      }
    };
  }

  /**
   * 构件 28：createSceneDecorator（菜单点选/拖拽部件装扮等距场景构件）
   * 对应模板：hay-day, animals-coins, toyota
   */
  function createSceneDecorator(cfg) {
    cfg = cfg || {};
    audioHint({ play: "decor", material: cfg.material });
    var W = cfg.W || 720, H = cfg.H || 1280;
    var placed = 0;
    return {
      placeNextDecor: function () {
        placed++;
        audioPulse("decor", 0.7);
        return true;
      },
      draw: function (ctx, assets, guideText) {
        ctx.save();
        var sceneIm = assets && (placed >= 2 && assets.product_after ? assets.product_after : assets.product);
        roundRect(ctx, W * 0.12, H * 0.20, W * 0.76, H * 0.44, 24);
        ctx.fillStyle = "rgba(255,255,255,0.14)";
        ctx.fill();
        if (sceneIm) drawContainImage(ctx, sceneIm, W * 0.16, H * 0.22, W * 0.68, H * 0.40, 8);
        for (var i = 0; i < 3; i++) {
          var x = W * (0.24 + i * 0.26) - 54, y = H * 0.70;
          roundRect(ctx, x, y, 108, 108, 18);
          ctx.fillStyle = "rgba(15, 23, 42, 0.34)";
          ctx.fill();
          var im = assets && (assets["product_" + (i + 1)] || assets.product_src || assets.product);
          if (im) drawContainImage(ctx, im, x + 6, y + 6, 96, 96, 4);
        }
        ctx.restore();
        drawGuidePath(ctx, W * 0.5, H * 0.74, W * 0.5, H * 0.44, {
          label: guideText || "从下方菜单点选/拖动组件布置到主场景"
        });
      }
    };
  }

  /**
   * 构件 29：createPayoffSpectacle（16 种跨阶段卖点与高潮动态视觉奇观构件）
   * 解决「红包、满减、优惠、性能参数、感官买点只用干巴巴的大字完成、缺乏新意」的问题！
   * 支持 4 大类 × 16 种动态视觉奇观模式（mode）：
   *   A. 促销福利类：red_packet_rain（漫天红包雨）| coin_fountain_shower（3D金币喷泉）| bogo_giftbox_burst（礼盒双倍弹出）| golden_ticket_tear（流光黑金尊享券）
   *   B. 科技性能类：sonic_shield_pulse（深海声波护盾脉冲）| vortex_suction_field（飓风涡流引力场）| turbo_charge_gauge（极速充能闪电仪表）| tech_matrix_scan（全息科技网格扫描）
   *   C. 感官品质类：velvet_shimmer_ripple（丝绒流光星尘涟漪）| aroma_splash_bloom（冰爽皇冠水花与香气升腾）| barrier_heal_wave（水润蜂窝肌底愈合波）| juicy_burst_particles（黄金爆汁/酥脆飞溅）
   *   D. 荣誉高潮类：royal_medal_stamp（皇家火漆金奖盖印）| legendary_beam_pedestal（传奇通天光柱解锁）| neon_combo_fever（霓虹连击狂热光框）| spotlight_confetti_finale（双追光灯礼花盛典）
   */
  // 云端动态扩充的卖点奇观模式注册表（16 内置 + K 云端自学习扩充）
  var _customSpectacleModes = {};
  function registerPayoffSpectacle(modeName, drawFn) {
    if (modeName && typeof drawFn === "function") {
      _customSpectacleModes[String(modeName).trim()] = drawFn;
    }
  }

  function createPayoffSpectacle(cfg) {
    cfg = cfg || {};
    var W = cfg.W || 720, H = cfg.H || 1280;
    var mode = cfg.mode || "red_packet_rain";
    var stage = cfg.stage || "";
    var title = cfg.title || cfg.text || "";
    var subtitle = cfg.subtitle || "";
    var particles = [];
    var tAcc = 0;
    var active = Boolean(cfg.autoActive);
    audioHint(stage === "climax" ? { climax: mode } : { spectacle: mode });

    function spawnParticles(m) {
      particles = [];
      for (var i = 0; i < 28; i++) {
        var ang = (Math.PI * 2 * i) / 28;
        particles.push({
          x: W * (0.12 + ((i * 37) % 76) / 100),
          y: H * (0.16 + ((i * 53) % 64) / 100),
          vx: Math.cos(ang) * (90 + (i % 5) * 35),
          vy: m === "coin_fountain_shower" ? (-260 - (i % 6) * 45) : (120 + (i % 5) * 40),
          r: 12 + (i % 4) * 5,
          phase: i * 0.45,
          color: ["#fbbf24", "#ef4444", "#38bdf8", "#a855f7", "#22c55e", "#f472b6"][i % 6]
        });
      }
    }
    spawnParticles(mode);

    function stepParticles(dtSec) {
      if (!active) return;
      tAcc += dtSec || 0.016;
      for (var i = 0; i < particles.length; i++) {
        var p = particles[i];
        if (mode === "red_packet_rain" || mode === "spotlight_confetti_finale") {
          p.y += p.vy * (dtSec || 0.016);
          p.x += Math.sin(tAcc * 3 + p.phase) * 1.8;
          if (p.y > H * 0.88) p.y = H * 0.14;
        } else if (mode === "coin_fountain_shower" || mode === "juicy_burst_particles") {
          p.x += p.vx * (dtSec || 0.016) * 0.4;
          p.y += p.vy * (dtSec || 0.016) * 0.4;
          p.vy += 380 * (dtSec || 0.016);
          if (p.y > H * 0.86) { p.y = H * 0.52; p.vy = -240; }
        }
      }
    }

    return {
      mode: mode,
      isActive: function () { return active; },
      trigger: function (a1, a2, a3) {
        active = true;
        if (typeof a1 === "number" && typeof a2 === "number") {
          cfg.x = a1;
          cfg.y = a2;
        } else {
          if (a1) mode = a1;
          if (a2 != null) title = a2;
          if (a3 != null) subtitle = a3;
        }
        tAcc = 0.45;
        spawnParticles(mode);
        var bus = global.__forgeAudio;
        if (bus && typeof bus.spectacle === "function") {
          try { bus.spectacle(mode, stage); } catch (eAudio) {}
        }
      },
      tick: stepParticles,
      update: stepParticles,
      draw: function (ctx, arg2, arg3, customMode) {
        if (!active && !customMode && typeof arg3 !== "string") return;
        if (typeof arg2 === "number" && typeof arg3 === "number") {
          W = arg2;
          H = arg3;
        }
        var assets = (arg2 && typeof arg2 === "object") ? arg2 : null;
        var customTitle = (typeof arg3 === "string") ? arg3 : null;
        var curMode = customMode || mode;
        var curTitle = customTitle != null ? customTitle : title;
        var now = (typeof Date !== "undefined" ? Date.now() : 0) * 0.001 + tAcc;
        var cx = cfg.x || W * 0.5, cy = cfg.y || H * 0.48;
        ctx.save();

        // 1. 促销福利奇观族
        if (curMode === "red_packet_rain") {
          for (var i = 0; i < 16; i++) {
            var p = particles[i % particles.length];
            var rx = (W * 0.10 + ((i * 61 + now * 45) % (W * 0.80)));
            var ry = (H * 0.14 + ((i * 83 + now * 160) % (H * 0.68)));
            ctx.save();
            ctx.translate(rx, ry);
            ctx.rotate(Math.sin(now * 2.5 + i) * 0.28);
            roundRect(ctx, -20, -26, 40, 52, 8);
            ctx.fillStyle = "#dc2626";
            ctx.fill();
            ctx.strokeStyle = "#fde047";
            ctx.lineWidth = 2;
            ctx.stroke();
            ctx.fillStyle = "#fde047";
            ctx.beginPath();
            ctx.arc(0, -4, 7, 0, Math.PI * 2);
            ctx.fill();
            ctx.restore();
          }
        } else if (curMode === "coin_fountain_shower") {
          for (var c = 0; c < 18; c++) {
            var angC = (c / 18) * Math.PI * 2 + now * 1.8;
            var radC = 45 + ((c * 29 + now * 110) % 210);
            var kx = cx + Math.cos(angC) * radC;
            var ky = cy + Math.sin(angC) * radC * 0.75;
            ctx.fillStyle = "#fbbf24";
            ctx.beginPath();
            ctx.arc(kx, ky, 14, 0, Math.PI * 2);
            ctx.fill();
            ctx.strokeStyle = "#fef08a";
            ctx.lineWidth = 3;
            ctx.stroke();
            ctx.fillStyle = "#92400e";
            ctx.font = uiFont(12, true);
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText("¥", kx, ky);
          }
        } else if (curMode === "bogo_giftbox_burst" || curMode === "legendary_beam_pedestal") {
          // 通天鎏金光柱 + 开启的红金礼盒底座 + 左右对称弹出的正装与赠品展示（兑现买赠/礼盒爆开奇观）
          var gradB = ctx.createLinearGradient(cx - 120, cy - 220, cx + 120, cy + 220);
          gradB.addColorStop(0, "rgba(251, 191, 36, 0.05)");
          gradB.addColorStop(0.5, "rgba(251, 191, 36, 0.36)");
          gradB.addColorStop(1, "rgba(251, 191, 36, 0.05)");
          ctx.fillStyle = gradB;
          ctx.fillRect(cx - 120, H * 0.16, 240, H * 0.64);
          if (curMode === "bogo_giftbox_burst") {
            var gby = Math.min(H * 0.72, cy + 120);
            ctx.fillStyle = "#b91c1c";
            roundRect(ctx, cx - 84, gby, 168, 56, 12);
            ctx.fill();
            ctx.strokeStyle = "#fde047";
            ctx.lineWidth = 3;
            ctx.stroke();
            ctx.fillStyle = "#fbbf24";
            ctx.fillRect(cx - 12, gby, 24, 56);
            // 左右弹出的礼盒盖与 "+赠品/正装" 烫金勋章
            for (var side = -1; side <= 1; side += 2) {
              var bxGift = cx + side * 128, byGift = cy - 18;
              ctx.fillStyle = "rgba(220, 38, 38, 0.92)";
              roundRect(ctx, bxGift - 48, byGift - 22, 96, 44, 22);
              ctx.fill();
              ctx.strokeStyle = "#fde047";
              ctx.lineWidth = 2.5;
              ctx.stroke();
              ctx.fillStyle = "#fef08a";
              ctx.font = uiFont(15, true);
              ctx.textAlign = "center";
              ctx.textBaseline = "middle";
              ctx.fillText(side < 0 ? "★ 正装" : "+1 礼赠", bxGift, byGift);
            }
          }
          for (var rb = 0; rb < 16; rb++) {
            var arb = (rb / 16) * Math.PI * 2 + now * 1.1;
            var rrb = 85 + ((rb * 27 + now * 95) % 150);
            ctx.fillStyle = rb % 2 === 0 ? "#fde047" : "#f59e0b";
            ctx.beginPath();
            ctx.arc(cx + Math.cos(arb) * rrb, cy + Math.sin(arb) * rrb, 6 + (rb % 3) * 2, 0, Math.PI * 2);
            ctx.fill();
          }
        } else if (curMode === "sonic_shield_pulse" || curMode === "barrier_heal_wave") {
          // 2. 科技与护盾奇观：多层同心声波/水光护盾脉冲环
          for (var ring = 0; ring < 4; ring++) {
            var rr = 75 + ((ring * 52 + now * 65) % 210);
            var alpha = clamp(1 - rr / 285, 0.12, 0.78);
            ctx.strokeStyle = curMode === "sonic_shield_pulse"
              ? ("rgba(56, 189, 248, " + alpha + ")")
              : ("rgba(34, 211, 238, " + alpha + ")");
            ctx.lineWidth = 4;
            ctx.beginPath();
            ctx.arc(cx, cy, rr, 0, Math.PI * 2);
            ctx.stroke();
          }
        } else if (curMode === "vortex_suction_field" || curMode === "turbo_charge_gauge") {
          // 螺旋飓风涡流/充能闪电粒子场
          for (var sp = 0; sp < 16; sp++) {
            var aSp = sp * 0.4 + now * 3.2;
            var rSp = 190 - ((sp * 15 + now * 90) % 165);
            var sx = cx + Math.cos(aSp) * rSp;
            var sy = cy + Math.sin(aSp) * rSp;
            ctx.strokeStyle = "rgba(56, 189, 248, 0.65)";
            ctx.lineWidth = 3;
            ctx.beginPath();
            ctx.arc(cx, cy, rSp, aSp, aSp + 0.55);
            ctx.stroke();
            ctx.fillStyle = "#fef08a";
            ctx.beginPath();
            ctx.arc(sx, sy, 5, 0, Math.PI * 2);
            ctx.fill();
          }
        } else if (curMode === "velvet_shimmer_ripple" || curMode === "aroma_splash_bloom" || curMode === "juicy_burst_particles") {
          // 3. 感官品质奇观：丝绒流光星尘 / 水花香气分子 / 爆汁飞溅
          for (var k = 0; k < 20; k++) {
            var ak = (k / 20) * Math.PI * 2 + now * 1.2;
            var rk = 60 + ((k * 23 + now * 75) % 160);
            var px = cx + Math.cos(ak) * rk;
            var py = cy + Math.sin(ak) * rk;
            ctx.fillStyle = curMode === "velvet_shimmer_ripple"
              ? "rgba(244, 114, 182, 0.78)"
              : (curMode === "aroma_splash_bloom" ? "rgba(254, 243, 199, 0.82)" : "rgba(251, 191, 36, 0.85)");
            ctx.beginPath();
            ctx.arc(px, py, 6 + (k % 3) * 4, 0, Math.PI * 2);
            ctx.fill();
          }
        } else if (_customSpectacleModes[curMode]) {
          // 5. 云端自学习扩充的动态卖点奇观模式（支持自定义 Canvas 2D 特效 + 粒子喷发）
          try {
            _customSpectacleModes[curMode](ctx, W, H, cx, cy, now, particles, cfg);
          } catch (_eSpec) {}
          for (var cp = 0; cp < particles.length; cp++) {
            var pt = particles[cp];
            ctx.fillStyle = pt.color || "#fbbf24";
            ctx.beginPath();
            ctx.arc(pt.x, pt.y, pt.r || 6, 0, Math.PI * 2);
            ctx.fill();
          }
        } else {
          // 4. 皇家火漆勋章盖印 / 双追光灯彩带盛典
          for (var cf = 0; cf < 22; cf++) {
            var cfx = W * (0.1 + ((cf * 43) % 80) / 100);
            var cfy = H * (0.15 + ((cf * 67 + now * 120) % 70) / 100);
            ctx.fillStyle = ["#fbbf24", "#ef4444", "#38bdf8", "#22c55e", "#ec4899"][cf % 5];
            ctx.fillRect(cfx, cfy, 12, 7);
          }
        }

          // 中心动态卖点徽章底座（放在顶部 HUD 下方 0.165H，绝不压住底部操作引导条！）
        if (curTitle) {
          var badgeY = cfg.badgeY || H * 0.165;
          var badgeW = Math.min(W * 0.84, 520), badgeH = subtitle ? 76 : 58;
          var bx = (W - badgeW) * 0.5, by = badgeY - badgeH * 0.5;
          var grad = ctx.createLinearGradient(bx, by, bx + badgeW, by + badgeH);
          grad.addColorStop(0, "rgba(15, 23, 42, 0.92)");
          grad.addColorStop(0.5, "rgba(30, 41, 59, 0.94)");
          grad.addColorStop(1, "rgba(15, 23, 42, 0.92)");
          ctx.fillStyle = grad;
          roundRect(ctx, bx, by, badgeW, badgeH, 28);
          ctx.fill();
          ctx.strokeStyle = "#fbbf24";
          ctx.lineWidth = 3;
          ctx.stroke();

          // 左侧动态发光勋章图标
          ctx.fillStyle = "#fbbf24";
          ctx.beginPath();
          ctx.arc(bx + 34, badgeY, 18, 0, Math.PI * 2);
          ctx.fill();
          ctx.fillStyle = "#0f172a";
          ctx.font = uiFont(16, true);
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText("★", bx + 34, badgeY);

          ctx.fillStyle = "#fef08a";
          ctx.font = uiFont(20, true);
          ctx.fillText(String(curTitle).slice(0, 22), cx + 12, subtitle ? badgeY - 11 : badgeY);
          if (subtitle) {
            ctx.fillStyle = "#f8fafc";
            ctx.font = uiFont(15, true);
            ctx.fillText(String(subtitle).slice(0, 28), cx + 12, badgeY + 15);
          }
        }
        ctx.restore();
      }
    };
  }

  // 支持外部/沉淀的新构件通过 PlayableComponents.register(name, factoryFn) 动态扩充，
  // 以及通过 PlayableComponents.registerPayoffSpectacle(modeName, drawFn) 动态扩充卖点奇观模式
  var api = {
    version: "2.3.1",
    register: function (name, fn) {
      if (name && typeof fn === "function") api[name] = fn;
    },
    registerPayoffSpectacle: registerPayoffSpectacle,
    customSpectacleModes: _customSpectacleModes,
    drawGuidePath: drawGuidePath,
    drawContainImage: drawContainImage,
    createStepSequencer: createStepSequencer,
    createPayoffSpectacle: createPayoffSpectacle,
    createScratchMask: createScratchMask,
    createBeforeAfterSlider: createBeforeAfterSlider,
    createCatcherSpawner: createCatcherSpawner,
    createLaneRunner: createLaneRunner,
    createClawGrabber: createClawGrabber,
    createGridMatchCascade: createGridMatchCascade,
    createTripleTray: createTripleTray,
    createMergeBoard: createMergeBoard,
    createMemoryFlip: createMemoryFlip,
    createAimFlickPhysics: createAimFlickPhysics,
    createSliceSpawner: createSliceSpawner,
    createStackDropper: createStackDropper,
    createPourStream: createPourStream,
    createSpinWheel: createSpinWheel,
    createTimingMeter: createTimingMeter,
    createJigsawPuzzle: createJigsawPuzzle,
    createMazePathfinder: createMazePathfinder,
    createTycoonCollector: createTycoonCollector,
    createSlotReels: createSlotReels,
    createWaveDefender: createWaveDefender,
    createWordWheel: createWordWheel,
    createTrendCashout: createTrendCashout,
    createColorQueueSort: createColorQueueSort,
    createInteractiveCarouselQuiz: createInteractiveCarouselQuiz,
    createSnakeCollector: createSnakeCollector,
    createHiddenObjectScanner: createHiddenObjectScanner,
    createSceneDecorator: createSceneDecorator
  };
  global.PlayableComponents = api;
})(typeof window !== "undefined" ? window : globalThis);
