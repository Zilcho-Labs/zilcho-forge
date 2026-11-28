// Requests to Forge for the sign-in and account screens.
export async function send(method, path, body) {
  let res;
  try {
    res = await fetch(path, {
      method,
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (e) {
    throw new Error("Cannot reach Zilcho Forge Media. Check that the server is running.");
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* not JSON */ }
  if (!res.ok) {
    const detail = data && typeof data.detail === "string" ? data.detail : "";
    const err = new Error(detail || "Something went wrong (error " + res.status + "). Try again.");
    err.status = res.status;
    err.reason = (data && data.reason) || "";
    throw err;
  }
  return data;
}
