import { ref } from "vue";
import { pluginStore } from "../lib/pluginStore";
import { sanitizeSftpPaneDefaultOpen, sanitizeSftpAutoConnectPref, sanitizeDirectoryFollowPref } from "../lib/workbenchLayout";

// SFTP 面板默认打开偏好：pluginStore 全局持久化（"false" = 新工作台仅终端）。
const SFTP_PANE_OPEN_KEY = "ssh-sftp-pane-open";
// 目录跟随全局偏好：pluginStore 持久化（"true" = 新工作台初始即开启；per-tab
// 的 workbenchState.followDirectory 仍优先，恢复的 tab 不被全局值覆盖）。
const FOLLOW_DIRECTORY_KEY = "ssh-follow-directory";
// SFTP 自动连接偏好：pluginStore 持久化（"false" = 连接成功后不自动加载
// SFTP 目录；服务端未开 SFTP 时避免每次连接弹错误横幅，issue #179）。
const SFTP_AUTO_CONNECT_KEY = "ssh-sftp-auto-connect";

export function useSftpPreferences() {
  const sftpPaneDefaultOpen = ref(loadSftpPaneDefaultOpen());
  const sftpAutoConnect = ref(loadSftpAutoConnect());

  // 全局偏好只影响新工作台的初始面板状态；当前工作台不被连带切换。
  function toggleSftpPaneDefaultOpen() {
    sftpPaneDefaultOpen.value = !sftpPaneDefaultOpen.value;
    try {
      pluginStore.setItem(SFTP_PANE_OPEN_KEY, sftpPaneDefaultOpen.value ? "true" : "false");
    } catch {
      // localStorage 不可用时偏好仅对当前会话生效。
    }
  }

  function loadSftpPaneDefaultOpen(): boolean {
    try {
      return sanitizeSftpPaneDefaultOpen(pluginStore.getItem(SFTP_PANE_OPEN_KEY));
    } catch {
      return false;
    }
  }

  // SFTP 自动连接全局偏好：关闭后连接成功不再自动加载 SFTP 目录（#179）。
  function toggleSftpAutoConnect() {
    sftpAutoConnect.value = !sftpAutoConnect.value;
    try {
      pluginStore.setItem(SFTP_AUTO_CONNECT_KEY, sftpAutoConnect.value ? "true" : "false");
    } catch {
      // localStorage 不可用时偏好仅对当前会话生效。
    }
  }

  function loadSftpAutoConnect(): boolean {
    try {
      return sanitizeSftpAutoConnectPref(pluginStore.getItem(SFTP_AUTO_CONNECT_KEY));
    } catch {
      return true;
    }
  }

  // 目录跟随全局偏好：开关切换时同步写入（与 per-tab workbenchState 并行，
  // 后者为恢复的 tab 提供更精确的状态；这里是新 tab 的缺省来源）。
  function loadDirectoryFollowPref(): boolean {
    try {
      return sanitizeDirectoryFollowPref(pluginStore.getItem(FOLLOW_DIRECTORY_KEY));
    } catch {
      return false;
    }
  }

  function persistDirectoryFollowPref(enabled: boolean) {
    try {
      pluginStore.setItem(FOLLOW_DIRECTORY_KEY, enabled ? "true" : "false");
    } catch {
      // pluginStore 不可用时全局偏好仅对当前会话生效，per-tab 恢复不受影响。
    }
  }

  return {
    sftpPaneDefaultOpen, sftpAutoConnect, toggleSftpPaneDefaultOpen, toggleSftpAutoConnect,
    loadDirectoryFollowPref, persistDirectoryFollowPref,
  };
}
