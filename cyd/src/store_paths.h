/*
 * store_paths.h — every HTTP path the firmware builds against the store.
 * [SPEC:CXC-STORE] [DEC-STORAGE-CONSOLIDATE-ONE-FACE]
 *
 * The store has ONE face: bus://, served by bus_storage.  The old
 * document_store (port 8421, /api/v1/documents/..., doc://) is retired, so the
 * firmware has exactly one base URL — the active binding's `store` plane — and
 * every request path is composed HERE, in one place, from that base:
 *
 *   bus://assets/<rel>        -> GET  <store>/api/v1/assets/<rel>
 *   bus://<path> (a blob)     -> GET/PUT <store>/api/v1/blob/<path>
 *   screen capture upload     -> PUT  <store>/api/v1/blob/captures/<cls>/<ms>.bmp
 *
 * (A document is just a blob: doc://c/id is bus://c/id.json.  No firmware
 * reads documents today; when one does, it builds the path with
 * store_blob_url, not a second route family.)
 *
 * Header-only and PURE (no ESP-IDF, no Arduino): it is compiled into the
 * display firmware (cyd/src), the headless controllers (firmware/reactive_core,
 * via -I) and the host selftest (env:native_bus_binding) without touching any
 * build's source list.  The selftest pins every shape below and carries a
 * negative control that a retired document-store path is REFUSED.
 *
 * Each builder returns the length written, or 0 when the result would not fit
 * (never a silently truncated URL — a shortened path is a different path).
 */

#ifndef STORE_PATHS_H
#define STORE_PATHS_H

#include <cstddef>
#include <cstdio>
#include <cstring>

/* The blob collection screen captures land in.  The retired document store
 * kept them as binary docs in its `captures` collection with ids
 * `<cls>/<ms>.bmp`; the consolidation's address rule keeps the id verbatim,
 * so a capture is bus://captures/<cls>/<ms>.bmp. */
static constexpr const char* kStoreCaptureCollection = "captures";

namespace store_paths_detail {
inline size_t finish(int n, char* out, size_t cap) {
    if (n < 0 || (size_t)n >= cap) {
        if (cap) out[0] = '\0';
        return 0;
    }
    return (size_t)n;
}
}  // namespace store_paths_detail

/* <store>/api/v1/assets/<rel> — `rel` is the bus://assets/ remainder. */
inline size_t store_asset_url(char* out, size_t cap, const char* store,
                              const char* rel) {
    if (!out || cap == 0 || !store || !rel) return 0;
    return store_paths_detail::finish(
        snprintf(out, cap, "%s/api/v1/assets/%s", store, rel), out, cap);
}

/* <store>/api/v1/blob/<path> — `path` is the bus:// remainder, e.g.
 * "apps/launcher.json" or "captures/cyd/1234.bmp". */
inline size_t store_blob_url(char* out, size_t cap, const char* store,
                             const char* path) {
    if (!out || cap == 0 || !store || !path) return 0;
    return store_paths_detail::finish(
        snprintf(out, cap, "%s/api/v1/blob/%s", store, path), out, cap);
}

/* <store>/api/v1/blob/captures/<cls>/<ms>.bmp — the capture upload target
 * (method PUT: bus_storage has no POST route). */
inline size_t store_capture_url(char* out, size_t cap, const char* store,
                                const char* cls, long long stamp_ms) {
    if (!out || cap == 0 || !store || !cls) return 0;
    return store_paths_detail::finish(
        snprintf(out, cap, "%s/api/v1/blob/%s/%s/%lld.bmp", store,
                 kStoreCaptureCollection, cls, stamp_ms),
        out, cap);
}

/* True if `url` still speaks the RETIRED document store: its route family
 * (/api/v1/documents, /api/v1/docs, /api/v1/collections, any /api/v1/doc...),
 * its port (:8421) or its scheme (doc://).  Used by the selftest as the
 * negative control, and available to any caller that wants to refuse loudly. */
inline bool store_url_is_retired(const char* url) {
    if (!url) return false;
    if (strstr(url, "doc://")) return true;
    if (strstr(url, ":8421")) return true;
    if (strstr(url, "/api/v1/doc")) return true;          /* documents, docs */
    if (strstr(url, "/api/v1/collections")) return true;
    return false;
}

#endif /* STORE_PATHS_H */
