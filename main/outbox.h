#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* 第 14 周：板端离线补传队列（outbox）。
 *
 * 存放位置：优先 SD 卡 <SD 挂载点>/outbox，SD 未挂载时退回 SPIFFS spool
 * 分区（/spool/outbox）。每条消息一个文件，先写 .part 再 rename，断电不会
 * 留下半条：
 *
 *   OBX1
 *   kind upload
 *   ts_ms 1797504539526
 *   ctype application/json
 *   url http://host/api/v1/upload
 *   <空行>
 *   <原始 body 字节>
 *
 * HTTP 发送不在这里做（认证头在 main.c 的 apply_auth_header 里）：调用方
 * 用 outbox_oldest() 取最旧一条 → outbox_read_body() 读 body → POST →
 * outbox_finish() 告知删文件/保留并更新计数。只有 uploader_task 调
 * oldest/finish，其它任务只调 outbox_enqueue()，互斥由本模块内部保证。
 */

typedef enum {
    OUTBOX_KIND_UPLOAD = 0,
    OUTBOX_KIND_PHOTO,
    OUTBOX_KIND_OBSERVATION,
    OUTBOX_KIND_EVENT,
} outbox_kind_t;

typedef enum {
    OUTBOX_FINISH_OK = 0,     /* 2xx：删文件、flushed++ */
    OUTBOX_FINISH_REJECTED,   /* 非 429 的 4xx：删文件、rejected++（不再重试） */
    OUTBOX_FINISH_KEEP,       /* 429/5xx/网络错：保留文件，下一轮再试 */
} outbox_finish_t;

typedef struct {
    bool     available;
    char     storage[8];      /* "sd" / "spiffs" / "none" */
    uint32_t pending;
    uint32_t flushed;
    uint32_t dropped;
    uint32_t rejected;
    uint32_t queue_limit;     /* 条数上限（OUTBOX_MAX_MSGS） */
    uint32_t bytes_used;
    bool     has_pending;
    uint64_t oldest_ts_ms;
    uint64_t newest_ts_ms;
} outbox_stats_t;

typedef struct {
    char          file[24];
    char          url[320];
    char          ctype[48];
    outbox_kind_t kind;
    uint64_t      ts_ms;
    size_t        body_len;
    size_t        file_size;
    uint32_t      seq;
} outbox_item_t;

/* 挂载存储（sd_mount 为 NULL/空 或目录不可用时退回 SPIFFS spool 分区）
 * 并恢复计数与待发清单。返回 true = outbox 可用。 */
bool outbox_init(const char *sd_mount);
bool outbox_available(void);
void outbox_get_stats(outbox_stats_t *out);
uint32_t outbox_pending_count(void);

/* 生成 6–64 位 [A-Za-z0-9_-] 的幂等键（服务端 msg_id 规则同口径）。 */
void outbox_new_msg_id(char *out, size_t out_len, const char *prefix);

/* 入队一条消息（满则淘汰最旧并 dropped++）。body 会被立即拷到存储。 */
bool outbox_enqueue(outbox_kind_t kind, const char *url, const char *ctype,
                    const void *body, size_t body_len, uint64_t ts_ms);

/* 取最旧一条（标记为 in-flight，淘汰时跳过它）。没有待发/已有 in-flight
 * 未 finish 时返回 false。 */
bool outbox_oldest(outbox_item_t *item);
/* 读 item 的 body 到堆（优先 PSRAM）；成功返回 true，调用方 free()。 */
bool outbox_read_body(const outbox_item_t *item, void **buf_out, size_t *len_out);
/* 告知发送结果：OK/REJECTED 删文件并累计，KEEP 仅解除 in-flight。 */
void outbox_finish(const outbox_item_t *item, outbox_finish_t outcome);

const char *outbox_kind_name(outbox_kind_t kind);
