import { onMounted, onUnmounted, watch, inject } from 'vue';

/**
 * 页面数据加载 + 定时刷新 + 响应顶栏「刷新」按钮
 * @param {Function} load 加载函数
 * @param {Number} interval 轮询间隔（毫秒），0 表示不轮询
 */
export function useAutoRefresh(load, interval = 0) {
  let timer = null;
  const refreshTick = inject('refreshTick', null);

  const stop = () => {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  };
  const start = () => {
    stop();
    if (interval > 0) timer = setInterval(() => { load(); }, interval);
  };

  onMounted(() => {
    load();
    start();
  });
  if (refreshTick) watch(refreshTick, () => load());
  onUnmounted(stop);
}
