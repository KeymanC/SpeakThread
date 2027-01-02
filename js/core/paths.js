/* SpeakThread — js/core/paths.js（R10-WP4，评审 R10-P2-04）。
 * 数据目录展示统一走本模块：
 * - 文件路径 / 备份路径 / 排障路径一律使用稳定 UID（data/users/<id>/）；
 * - 昵称只作为展示标签（userDataLabel），不参与目录拼接——用户改名不迁移目录、
 *   不重命名历史备份（后端目录名即 UID，见 backend 用户注册表）。
 * 纯函数，无 DOM 依赖，可直接在 Node 测试中断言。 */

// 无登录态（后端离线降级 / 首启）时后端以默认用户 u_default 落盘
export const DEFAULT_UID = 'u_default';

/** 稳定数据目录路径：只用 auth.id，昵称绝不参与拼接。 */
export function userDataDir(auth) {
  const id = (auth && auth.id) || DEFAULT_UID;
  return `data/users/${id}/`;
}

/** 展示标签：UID + 昵称（昵称缺失时只显示 UID）。例："u_1/（Alice）"。 */
export function userDataLabel(auth) {
  const id = (auth && auth.id) || DEFAULT_UID;
  const name = auth && auth.name;
  return name ? `${id}/（${name}）` : `${id}/`;
}
