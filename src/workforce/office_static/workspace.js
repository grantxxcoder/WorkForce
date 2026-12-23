// Which of the host's workspaces this tab is in. Every request the office makes carries
// it, so a new request, the inbox and the scorecard are that workspace's. Kept per tab.
const KEY = "office-workspace";

/** The workspace's id as text, or "" for the main one. */
export function currentWorkspace() {
  try {
    return sessionStorage.getItem(KEY) || "";
  } catch {
    return "";
  }
}

/** Switch to a workspace ("" or null is the main one) and tell the rest of the office. */
export function setWorkspace(id, name = "") {
  const value = id == null ? "" : String(id);
  if (value === currentWorkspace()) return;
  try {
    value ? sessionStorage.setItem(KEY, value) : sessionStorage.removeItem(KEY);
  } catch {
    // Kept for this page only.
  }
  dispatchEvent(new CustomEvent("office:workspace", { detail: { id: value, name } }));
}

/** The header that says which workspace a request is for. */
export function workspaceHeaders() {
  const id = currentWorkspace();
  return id ? { "X-Office-Workspace": id } : {};
}
