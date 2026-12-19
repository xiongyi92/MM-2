/* 告警提示音：Web Audio 合成蜂鸣（无需音频文件），首次用户交互后解除自动播放限制 */

let ctx = null;

function getCtx() {
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  if (!ctx) {
    try { ctx = new AC(); } catch (e) { ctx = null; }
  }
  if (ctx && ctx.state === 'suspended') ctx.resume().catch(() => {});
  return ctx;
}

/* 在用户首次点击/按键时调用，提前解锁音频上下文 */
export function unlockAudio() {
  getCtx();
}

function tone(c, freq, start, dur, type, gainPeak) {
  const osc = c.createOscillator();
  const g = c.createGain();
  osc.type = type || 'sine';
  osc.frequency.setValueAtTime(freq, start);
  g.gain.setValueAtTime(0.0001, start);
  g.gain.exponentialRampToValueAtTime(gainPeak || 0.2, start + 0.02);
  g.gain.exponentialRampToValueAtTime(0.0001, start + dur);
  osc.connect(g);
  g.connect(c.destination);
  osc.start(start);
  osc.stop(start + dur + 0.02);
}

/**
 * 播放告警提示音
 * @param {string} severity critical | warning | info
 * @param {boolean} enabled 用户是否开启提示音（未开启静默返回）
 * @returns {boolean} 是否实际播放
 */
export function playAlertSound(severity, enabled) {
  if (!enabled) return false;
  const c = getCtx();
  if (!c) return false;
  try {
    const t = c.currentTime + 0.02;
    if (severity === 'critical') {
      // 紧急：两轮急促三连高音
      for (let r = 0; r < 2; r++) {
        tone(c, 988, t + r * 0.62, 0.16, 'square', 0.16);
        tone(c, 988, t + r * 0.62 + 0.2, 0.16, 'square', 0.16);
        tone(c, 1175, t + r * 0.62 + 0.4, 0.18, 'square', 0.16);
      }
    } else if (severity === 'info') {
      tone(c, 660, t, 0.14, 'sine', 0.2);
      tone(c, 880, t + 0.16, 0.2, 'sine', 0.2);
    } else {
      // warning：两声
      tone(c, 740, t, 0.18, 'triangle', 0.24);
      tone(c, 740, t + 0.26, 0.22, 'triangle', 0.24);
    }
    return true;
  } catch (e) {
    return false;
  }
}
