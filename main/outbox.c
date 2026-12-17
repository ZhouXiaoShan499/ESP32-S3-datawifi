#include "outbox.h"

#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_spiffs.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

static const char *TAG = "outbox";

#define OUTBOX_MAX_MSGS        64
#define OUTBOX_MAX_BYTES       (512 * 1024)
#define OUTBOX_MAX_MSG_BYTES   (256 * 1024)
#define OUTBOX_ROOT_MAX        48
#define OUTBOX_SPIFFS_BASE     "/spool"
#define OUTBOX_SPIFFS_LABEL    "spool"

static SemaphoreHandle_t s_mutex = NULL;
static bool     s_mounted = false;
static char     s_root[OUTBOX_ROOT_MAX] = {0};
static char     s_storage[8] = "none";

static uint32_t s_pending = 0;
static uint32_t s_bytes_used = 0;
static uint32_t s_flushed = 0;
static uint32_t s_dropped = 0;
static uint32_t s_rejected = 0;
static uint32_t s_next_seq = 1;
static bool     s_has_pending = false;
static uint64_t s_oldest_ts_ms = 0;
static uint64_t s_newest_ts_ms = 0;
static char     s_inflight[24] = {0};

typedef struct {
    uint32_t pending;
    uint32_t bytes_used;
    uint32_t max_seq;
    bool     has;
    uint64_t oldest;
    uint64_t newest;
} outbox_scan_t;

typedef struct {
    outbox_kind_t kind;
    uint64_t      ts_ms;
    char          ctype[48];
    char          url[320];
} outbox_header_t;

const char *outbox_kind_name(outbox_kind_t kind)
{
    switch (kind) {
    case OUTBOX_KIND_UPLOAD:      return "upload";
    case OUTBOX_KIND_PHOTO:       return "photo";
    case OUTBOX_KIND_OBSERVATION: return "observation";
    case OUTBOX_KIND_EVENT:       return "event";
    default:                      return "unknown";
    }
}

static bool kind_from_name(const char *s, outbox_kind_t *out)
{
    if (strcmp(s, "upload") == 0)      { *out = OUTBOX_KIND_UPLOAD; return true; }
    if (strcmp(s, "photo") == 0)       { *out = OUTBOX_KIND_PHOTO; return true; }
    if (strcmp(s, "observation") == 0) { *out = OUTBOX_KIND_OBSERVATION; return true; }
    if (strcmp(s, "event") == 0)       { *out = OUTBOX_KIND_EVENT; return true; }
    return false;
}

static void root_path(char *out, size_t out_len, const char *name)
{
    snprintf(out, out_len, "%s/%s", s_root, name);
}

/* "b" + 8 位十进制序号 + ".msg"（共 13 字符） */
static bool is_msg_name(const char *name, uint32_t *seq_out)
{
    if (strlen(name) != 13 || name[0] != 'b' || strcmp(name + 9, ".msg") != 0) {
        return false;
    }
    uint32_t seq = 0;
    for (int i = 1; i <= 8; i++) {
        if (!isdigit((unsigned char)name[i])) {
            return false;
        }
        seq = seq * 10 + (uint32_t)(name[i] - '0');
    }
    if (seq == 0) {
        return false;
    }
    if (seq_out) {
        *seq_out = seq;
    }
    return true;
}

static bool is_part_name(const char *name)
{
    size_t n = strlen(name);
    return (n > 5 && name[0] == 'b' && strcmp(name + n - 5, ".part") == 0);
}

/* 读文件头（OBX1 + key value 行 + 空行），成功时 ftell 停在 body 起点。 */
static bool read_header(FILE *f, outbox_header_t *h, long *body_offset)
{
    char line[384];
    bool magic = false, have_kind = false, have_url = false;
    memset(h, 0, sizeof(*h));
    snprintf(h->ctype, sizeof(h->ctype), "application/json");

    for (int lines = 0; lines < 12; lines++) {
        if (!fgets(line, sizeof(line), f)) {
            return false;
        }
        if (strcmp(line, "\n") == 0 || strcmp(line, "\r\n") == 0) {
            long pos = ftell(f);
            if (!magic || !have_kind || !have_url || pos < 0) {
                return false;
            }
            *body_offset = pos;
            return true;
        }
        char *nl = strpbrk(line, "\r\n");
        if (nl) {
            *nl = '\0';
        }
        if (lines == 0) {
            if (strcmp(line, "OBX1") != 0) {
                return false;
            }
            magic = true;
        } else if (strncmp(line, "kind ", 5) == 0) {
            have_kind = kind_from_name(line + 5, &h->kind);
        } else if (strncmp(line, "ts_ms ", 6) == 0) {
            h->ts_ms = strtoull(line + 6, NULL, 10);
        } else if (strncmp(line, "ctype ", 6) == 0) {
            snprintf(h->ctype, sizeof(h->ctype), "%.47s", line + 6);
        } else if (strncmp(line, "url ", 4) == 0) {
            snprintf(h->url, sizeof(h->url), "%.319s", line + 4);
            have_url = h->url[0] != '\0';
        }
    }
    return false;
}

static void scan_dir_locked(outbox_scan_t *r, bool remove_stale_parts)
{
    memset(r, 0, sizeof(*r));
    DIR *dir = opendir(s_root);
    if (!dir) {
        return;
    }
    struct dirent *de;
    while ((de = readdir(dir)) != NULL) {
        const char *name = de->d_name;
        if (remove_stale_parts && is_part_name(name)) {
            char path[OUTBOX_ROOT_MAX + 32];
            root_path(path, sizeof(path), name);
            unlink(path);
            continue;
        }
        uint32_t seq = 0;
        if (!is_msg_name(name, &seq)) {
            continue;
        }
        char path[OUTBOX_ROOT_MAX + 32];
        root_path(path, sizeof(path), name);
        struct stat st;
        if (stat(path, &st) != 0) {
            continue;
        }
        if (seq > r->max_seq) {
            r->max_seq = seq;
        }
        r->pending++;
        r->bytes_used += (uint32_t)st.st_size;
        FILE *f = fopen(path, "rb");
        outbox_header_t h;
        long off = 0;
        if (f) {
            if (read_header(f, &h, &off)) {
                if (!r->has || h.ts_ms < r->oldest) {
                    r->oldest = h.ts_ms;
                }
                if (!r->has || h.ts_ms > r->newest) {
                    r->newest = h.ts_ms;
                }
                r->has = true;
            }
            fclose(f);
        }
    }
    closedir(dir);
}

static void apply_scan_locked(const outbox_scan_t *r)
{
    s_pending = r->pending;
    s_bytes_used = r->bytes_used;
    s_has_pending = r->has;
    s_oldest_ts_ms = r->has ? r->oldest : 0;
    s_newest_ts_ms = r->has ? r->newest : 0;
    if (r->max_seq >= s_next_seq) {
        s_next_seq = r->max_seq + 1;
    }
}

static void meta_path(char *out, size_t out_len)
{
    root_path(out, out_len, "meta.txt");
}

static void load_meta_locked(void)
{
    char path[OUTBOX_ROOT_MAX + 32];
    meta_path(path, sizeof(path));
    FILE *f = fopen(path, "rb");
    if (!f) {
        return;
    }
    char line[96];
    while (fgets(line, sizeof(line), f)) {
        unsigned v = 0;
        if (sscanf(line, "flushed %u", &v) == 1) {
            s_flushed = v;
        } else if (sscanf(line, "dropped %u", &v) == 1) {
            s_dropped = v;
        } else if (sscanf(line, "rejected %u", &v) == 1) {
            s_rejected = v;
        }
    }
    fclose(f);
}

static void save_meta_locked(void)
{
    char tmp[OUTBOX_ROOT_MAX + 32];
    char path[OUTBOX_ROOT_MAX + 32];
    root_path(tmp, sizeof(tmp), "meta.tmp");
    meta_path(path, sizeof(path));
    FILE *f = fopen(tmp, "wb");
    if (!f) {
        ESP_LOGW(TAG, "[outbox] cannot write %s (errno=%d)", tmp, errno);
        return;
    }
    fprintf(f, "flushed %u\ndropped %u\nrejected %u\n",
            (unsigned)s_flushed, (unsigned)s_dropped, (unsigned)s_rejected);
    fflush(f);
    fclose(f);
    /* FatFs 的 rename 不覆盖已存在的目标：先删旧文件。两步之间掉电只会
     * 丢计数（回到 0），不会丢待发消息。 */
    unlink(path);
    if (rename(tmp, path) != 0) {
        ESP_LOGW(TAG, "[outbox] meta rename failed (errno=%d)", errno);
        unlink(tmp);
    }
}

bool outbox_init(const char *sd_mount)
{
    if (s_mutex) {
        return s_mounted;
    }
    s_mutex = xSemaphoreCreateMutex();
    if (!s_mutex) {
        return false;
    }

    bool mounted = false;
    if (sd_mount && sd_mount[0]) {
        snprintf(s_root, sizeof(s_root), "%s/outbox", sd_mount);
        if (mkdir(s_root, 0775) == 0 || errno == EEXIST) {
            DIR *probe = opendir(s_root);
            if (probe) {
                closedir(probe);
                mounted = true;
                snprintf(s_storage, sizeof(s_storage), "sd");
            }
        }
    }
    if (!mounted) {
        esp_vfs_spiffs_conf_t conf = {
            .base_path = OUTBOX_SPIFFS_BASE,
            .partition_label = OUTBOX_SPIFFS_LABEL,
            .max_files = 4,
            .format_if_mount_failed = true,
        };
        esp_err_t err = esp_vfs_spiffs_register(&conf);
        if (err != ESP_OK) {
            ESP_LOGW(TAG, "[outbox] spiffs '%s' mount failed: %s",
                     OUTBOX_SPIFFS_LABEL, esp_err_to_name(err));
        } else {
            snprintf(s_root, sizeof(s_root), "%s/outbox", OUTBOX_SPIFFS_BASE);
            if (mkdir(s_root, 0775) == 0 || errno == EEXIST) {
                DIR *probe = opendir(s_root);
                if (probe) {
                    closedir(probe);
                    mounted = true;
                    snprintf(s_storage, sizeof(s_storage), "spiffs");
                }
            }
        }
    }

    if (!mounted) {
        s_mounted = false;
        s_root[0] = '\0';
        ESP_LOGW(TAG, "[outbox] no storage (SD not mounted, spiffs failed) - "
                      "offline queueing disabled");
        return false;
    }

    xSemaphoreTake(s_mutex, portMAX_DELAY);
    outbox_scan_t sr;
    scan_dir_locked(&sr, true);
    apply_scan_locked(&sr);
    load_meta_locked();
    s_mounted = true;
    s_inflight[0] = '\0';
    xSemaphoreGive(s_mutex);

    ESP_LOGI(TAG, "[outbox] ready root=%s storage=%s pending=%u"
                  " bytes=%u flushed=%u dropped=%u"
                  " rejected=%u limit=%d/%d B",
             s_root, s_storage, (unsigned)s_pending, (unsigned)s_bytes_used,
             (unsigned)s_flushed, (unsigned)s_dropped, (unsigned)s_rejected,
             OUTBOX_MAX_MSGS, OUTBOX_MAX_BYTES);
    return true;
}

bool outbox_available(void)
{
    return s_mounted;
}

void outbox_get_stats(outbox_stats_t *out)
{
    if (!out) {
        return;
    }
    memset(out, 0, sizeof(*out));
    snprintf(out->storage, sizeof(out->storage), "%s", s_storage);
    out->queue_limit = OUTBOX_MAX_MSGS;
    if (!s_mutex) {
        return;
    }
    xSemaphoreTake(s_mutex, portMAX_DELAY);
    out->available = s_mounted;
    out->pending = s_pending;
    out->bytes_used = s_bytes_used;
    out->flushed = s_flushed;
    out->dropped = s_dropped;
    out->rejected = s_rejected;
    out->has_pending = s_has_pending;
    out->oldest_ts_ms = s_oldest_ts_ms;
    out->newest_ts_ms = s_newest_ts_ms;
    xSemaphoreGive(s_mutex);
}

uint32_t outbox_pending_count(void)
{
    if (!s_mutex) {
        return 0;
    }
    xSemaphoreTake(s_mutex, portMAX_DELAY);
    uint32_t n = s_pending;
    xSemaphoreGive(s_mutex);
    return n;
}

void outbox_new_msg_id(char *out, size_t out_len, const char *prefix)
{
    if (!out || out_len == 0) {
        return;
    }
    snprintf(out, out_len, "%s-%08" PRIx32 "%08" PRIx32,
             prefix ? prefix : "m", esp_random(), esp_random());
}

/* 淘汰最旧一条（跳过正在发送的 in-flight 文件）。调用方持锁。 */
static bool evict_oldest_locked(void)
{
    DIR *dir = opendir(s_root);
    if (!dir) {
        return false;
    }
    char best_name[24] = {0};
    uint32_t best_seq = UINT32_MAX;
    struct dirent *de;
    while ((de = readdir(dir)) != NULL) {
        uint32_t seq = 0;
        if (!is_msg_name(de->d_name, &seq) || seq >= best_seq) {
            continue;
        }
        if (s_inflight[0] && strcmp(s_inflight, de->d_name) == 0) {
            continue;
        }
        best_seq = seq;
        snprintf(best_name, sizeof(best_name), "%.23s", de->d_name);
    }
    closedir(dir);
    if (best_name[0] == '\0') {
        return false;
    }
    char path[OUTBOX_ROOT_MAX + 32];
    root_path(path, sizeof(path), best_name);
    if (unlink(path) != 0) {
        return false;
    }
    s_dropped++;
    ESP_LOGW(TAG, "[outbox] full: dropped oldest %s (dropped=%u)",
             best_name, (unsigned)s_dropped);
    return true;
}

bool outbox_enqueue(outbox_kind_t kind, const char *url, const char *ctype,
                    const void *body, size_t body_len, uint64_t ts_ms)
{
    if (!s_mounted || !url || !ctype || !body || body_len == 0) {
        return false;
    }
    if (body_len > OUTBOX_MAX_MSG_BYTES) {
        ESP_LOGW(TAG, "[outbox] message too large (%u B > %d B) - not queued",
                 (unsigned)body_len, OUTBOX_MAX_MSG_BYTES);
        return false;
    }

    xSemaphoreTake(s_mutex, portMAX_DELAY);
    if (!s_mounted) {
        xSemaphoreGive(s_mutex);
        return false;
    }

    /* 头部预留 512 B：实际头部 100~250 B，宁多勿少。 */
    const uint32_t need = (uint32_t)body_len + 512;
    bool evicted = false;
    while ((s_pending + 1 > OUTBOX_MAX_MSGS) ||
           (s_bytes_used + need > OUTBOX_MAX_BYTES)) {
        if (!evict_oldest_locked()) {
            ESP_LOGW(TAG, "[outbox] queue full and nothing evictable "
                          "(pending=%u, bytes=%u) - reject enqueue",
                     (unsigned)s_pending, (unsigned)s_bytes_used);
            save_meta_locked();
            xSemaphoreGive(s_mutex);
            return false;
        }
        evicted = true;
        /* 每次淘汰后重扫，保持 pending/bytes/oldest/newest 与磁盘一致。 */
        outbox_scan_t sr;
        scan_dir_locked(&sr, false);
        s_pending = sr.pending;
        s_bytes_used = sr.bytes_used;
        s_has_pending = sr.has;
        s_oldest_ts_ms = sr.has ? sr.oldest : 0;
        s_newest_ts_ms = sr.has ? sr.newest : 0;
    }
    if (evicted) {
        save_meta_locked();
    }

    char name[24];
    char tmp_name[24];
    char path[OUTBOX_ROOT_MAX + 32];
    char tmp_path[OUTBOX_ROOT_MAX + 32];
    uint32_t seq = s_next_seq;
    snprintf(name, sizeof(name), "b%08" PRIu32 ".msg", seq);
    snprintf(tmp_name, sizeof(tmp_name), "b%08" PRIu32 ".part", seq);
    root_path(tmp_path, sizeof(tmp_path), tmp_name);
    root_path(path, sizeof(path), name);

    FILE *f = fopen(tmp_path, "wb");
    if (!f) {
        ESP_LOGW(TAG, "[outbox] cannot open %s for write (errno=%d)", tmp_path, errno);
        xSemaphoreGive(s_mutex);
        return false;
    }
    bool wr_ok = true;
    if (fprintf(f, "OBX1\nkind %s\nts_ms %" PRIu64 "\nctype %s\nurl %s\n\n",
                outbox_kind_name(kind), ts_ms, ctype, url) < 0) {
        wr_ok = false;
    }
    if (wr_ok && fwrite(body, 1, body_len, f) != body_len) {
        wr_ok = false;
    }
    if (fflush(f) != 0) {
        wr_ok = false;
    }
    fclose(f);
    if (!wr_ok) {
        unlink(tmp_path);
        ESP_LOGW(TAG, "[outbox] write failed: %s (errno=%d)", tmp_path, errno);
        xSemaphoreGive(s_mutex);
        return false;
    }
    if (rename(tmp_path, path) != 0) {
        ESP_LOGW(TAG, "[outbox] rename %s -> %s failed (errno=%d)",
                 tmp_path, path, errno);
        unlink(tmp_path);
        xSemaphoreGive(s_mutex);
        return false;
    }
    s_next_seq++;

    struct stat st;
    uint32_t fsize = (stat(path, &st) == 0) ? (uint32_t)st.st_size : need;
    s_pending++;
    s_bytes_used += fsize;
    if (!s_has_pending || ts_ms < s_oldest_ts_ms) {
        s_oldest_ts_ms = ts_ms;
    }
    if (!s_has_pending || ts_ms > s_newest_ts_ms) {
        s_newest_ts_ms = ts_ms;
    }
    s_has_pending = true;
    uint32_t log_pending = s_pending;
    uint32_t log_bytes = s_bytes_used;
    xSemaphoreGive(s_mutex);

    ESP_LOGI(TAG, "[outbox] enqueue kind=%s seq=%u bytes=%u total_pending=%u bytes_used=%u",
             outbox_kind_name(kind), (unsigned)seq, (unsigned)body_len,
             (unsigned)log_pending, (unsigned)log_bytes);
    return true;
}

bool outbox_oldest(outbox_item_t *item)
{
    if (!item || !s_mounted) {
        return false;
    }
    memset(item, 0, sizeof(*item));
    xSemaphoreTake(s_mutex, portMAX_DELAY);
    if (!s_mounted || s_inflight[0] != '\0') {
        xSemaphoreGive(s_mutex);
        return false;
    }
    DIR *dir = opendir(s_root);
    if (!dir) {
        xSemaphoreGive(s_mutex);
        return false;
    }
    uint32_t best_seq = UINT32_MAX;
    struct dirent *de;
    while ((de = readdir(dir)) != NULL) {
        uint32_t seq = 0;
        if (is_msg_name(de->d_name, &seq) && seq < best_seq) {
            best_seq = seq;
            snprintf(item->file, sizeof(item->file), "%.23s", de->d_name);
        }
    }
    closedir(dir);
    if (item->file[0] == '\0') {
        xSemaphoreGive(s_mutex);
        return false;
    }

    char path[OUTBOX_ROOT_MAX + 32];
    root_path(path, sizeof(path), item->file);
    struct stat st;
    if (stat(path, &st) != 0) {
        xSemaphoreGive(s_mutex);
        return false;
    }
    FILE *f = fopen(path, "rb");
    if (f) {
        outbox_header_t h;
        long off = 0;
        if (read_header(f, &h, &off)) {
            item->kind = h.kind;
            item->ts_ms = h.ts_ms;
            snprintf(item->ctype, sizeof(item->ctype), "%s", h.ctype);
            snprintf(item->url, sizeof(item->url), "%s", h.url);
            item->seq = best_seq;
            item->file_size = (size_t)st.st_size;
            item->body_len = ((size_t)st.st_size > (size_t)off)
                                 ? ((size_t)st.st_size - (size_t)off) : 0;
        }
        fclose(f);
    }
    if (item->url[0] == '\0' || item->body_len == 0) {
        ESP_LOGW(TAG, "[outbox] corrupt message %s - dropping (rejected++)",
                 item->file);
        unlink(path);
        s_rejected++;
        outbox_scan_t sr;
        scan_dir_locked(&sr, false);
        apply_scan_locked(&sr);
        save_meta_locked();
        xSemaphoreGive(s_mutex);
        memset(item, 0, sizeof(*item));
        return false;
    }
    snprintf(s_inflight, sizeof(s_inflight), "%.23s", item->file);
    xSemaphoreGive(s_mutex);
    return true;
}

bool outbox_read_body(const outbox_item_t *item, void **buf_out, size_t *len_out)
{
    if (!item || !buf_out || !len_out || item->body_len == 0) {
        return false;
    }
    *buf_out = NULL;
    *len_out = 0;
    char path[OUTBOX_ROOT_MAX + 32];
    root_path(path, sizeof(path), item->file);
    FILE *f = fopen(path, "rb");
    if (!f) {
        return false;
    }
    outbox_header_t h;
    long off = 0;
    if (!read_header(f, &h, &off)) {
        fclose(f);
        return false;
    }
    size_t len = item->body_len;
    char *buf = heap_caps_malloc(len + 1, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!buf) {
        buf = malloc(len + 1);
    }
    if (!buf) {
        fclose(f);
        return false;
    }
    size_t got = fread(buf, 1, len, f);
    fclose(f);
    if (got != len) {
        free(buf);
        return false;
    }
    buf[len] = '\0';
    *buf_out = buf;
    *len_out = len;
    return true;
}

void outbox_finish(const outbox_item_t *item, outbox_finish_t outcome)
{
    if (!item || !s_mounted) {
        return;
    }
    xSemaphoreTake(s_mutex, portMAX_DELAY);
    if (s_inflight[0] && strcmp(s_inflight, item->file) == 0) {
        s_inflight[0] = '\0';
    }
    if (outcome != OUTBOX_FINISH_KEEP) {
        char path[OUTBOX_ROOT_MAX + 32];
        root_path(path, sizeof(path), item->file);
        if (unlink(path) == 0) {
            if (outcome == OUTBOX_FINISH_OK) {
                s_flushed++;
            } else {
                s_rejected++;
            }
            outbox_scan_t sr;
            scan_dir_locked(&sr, false);
            s_pending = sr.pending;
            s_bytes_used = sr.bytes_used;
            s_has_pending = sr.has;
            s_oldest_ts_ms = sr.has ? sr.oldest : 0;
            s_newest_ts_ms = sr.has ? sr.newest : 0;
        } else {
            ESP_LOGW(TAG, "[outbox] unlink %s failed (errno=%d) - counters unchanged",
                     item->file, errno);
        }
        save_meta_locked();
        ESP_LOGI(TAG, "[outbox] finish %s seq=%u -> %s "
                      "(pending=%u flushed=%u dropped=%u rejected=%u)",
                 outbox_kind_name(item->kind), (unsigned)item->seq,
                 outcome == OUTBOX_FINISH_OK ? "OK" : "REJECTED",
                 (unsigned)s_pending, (unsigned)s_flushed,
                 (unsigned)s_dropped, (unsigned)s_rejected);
    }
    xSemaphoreGive(s_mutex);
}
