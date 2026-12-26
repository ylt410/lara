#!/usr/bin/env python3
"""Patch Terminus KASLR resolver to be safe on 8GB iPhones (avoid system jetsam)."""
from pathlib import Path


def replace_once(text: str, old: str, new: str, label: str) -> str:
    cnt = text.count(old)
    assert cnt == 1, f"{label}: expected 1 match, got {cnt}\n--- old ---\n{old[:300]}"
    return text.replace(old, new, 1)


base = Path("lara/kexploit/terminus")

# 1) kaslr_slide.c: cap squeeze memory, raise headroom margin, soften sustain walk,
#    throttle LZFSE pread loop, cap park pool.
kc = (base / "kaslr_slide.c").read_text()

kc = replace_once(
    kc,
    "#define PARK 800\n#define PARK_POOL 1900   /* kern.num_taskthreads is 2048 */",
    "#define PARK 800\n#define PARK_POOL 1024   /* lara: cap pool on 8GB devices */",
    "PARK_POOL",
)

kc = replace_once(
    kc,
    "\t\t\tfor (size_t j = 0; q && j < SQ_CHUNK / 8 && !sustain_stop; j += KPAGE / 8)\n"
    "\t\t\t\tacc += q[j];\n"
    "\t\t\tpthread_mutex_unlock(&sq_lock);\n"
    "\t\t\t(void)acc;\n"
    "\t\t}\n"
    "\t\tusleep(50 * 1000);",
    "\t\t\tfor (size_t j = 0; q && j < SQ_CHUNK / 8 && !sustain_stop; j += 4 * KPAGE / 8)\n"
    "\t\t\t\tacc += q[j];\n"
    "\t\t\tpthread_mutex_unlock(&sq_lock);\n"
    "\t\t\t(void)acc;\n"
    "\t\t}\n"
    "\t\tusleep(200 * 1000);",
    "sustain_thread",
)

kc = replace_once(
    kc,
    "#define SQ_CHUNK (16u << 20)\n#define SQ_APP_MARGIN (384ull << 20)",
    "#define SQ_CHUNK (16u << 20)\n"
    "/* lara: on 8GB devices never squeeze down to 384MB headroom. Hold at most\n"
    " * 2GB of incompressible pages and always leave >=1.25GB headroom so system\n"
    " * daemons (SpringBoard / chronod) and the app itself avoid jetsam. */\n"
    "#define SQ_APP_MARGIN (1280ull << 20)\n"
    "#define SQ_MAX_HOLD (2048ull << 20)",
    "SQ defines",
)

kc = replace_once(
    kc,
    "\tsq_cap = (int)(avail / SQ_CHUNK) + 1;\n"
    "\tif (!(sq = calloc((size_t)sq_cap, sizeof *sq)))\n"
    "\t\treturn 0;",
    "\tsize_t budget = avail > SQ_APP_MARGIN ? avail - SQ_APP_MARGIN : 0;\n"
    "\tif (budget > SQ_MAX_HOLD)\n"
    "\t\tbudget = SQ_MAX_HOLD;\n"
    "\tsq_cap = (int)(budget / SQ_CHUNK);\n"
    "\tif (sq_cap <= 0 || !(sq = calloc((size_t)sq_cap, sizeof *sq)))\n"
    "\t\treturn 0;",
    "squeeze cap",
)

kc = replace_once(
    kc,
    "\tif (avail < SQ_APP_MARGIN / 2 && sq_n > 0) {",
    "\tif (avail < SQ_APP_MARGIN && sq_n > 0) {",
    "squeeze_hold backoff",
)

kc = replace_once(
    kc,
    "\t\tif (got < 0)\n"
    "\t\t\tcontinue;",
    "\t\tif (got < 0) {\n"
    "\t\t\tusleep(3000);\n"
    "\t\t\tcontinue;\n"
    "\t\t}",
    "harvest miss throttle",
)

kc = replace_once(
    kc,
    "\t\tpthread_mutex_unlock(&g_lock);\n"
    "\t}\n"
    "\tfree(buf);\n"
    "\treturn NULL;\n"
    "}",
    "\t\tpthread_mutex_unlock(&g_lock);\n"
    "\t\t/* lara: pace decmpfs decompression so page-cache churn cannot starve\n"
    "\t\t * the VM and trigger system-wide jetsam on 8GB devices. */\n"
    "\t\tusleep(1500);\n"
    "\t}\n"
    "\tfree(buf);\n"
    "\treturn NULL;\n"
    "}",
    "harvest hit throttle",
)

(base / "kaslr_slide.c").write_text(kc)

# 2) krw.m: give the gentler KASLR disclosure up to 120s by default.
kw = (base / "krw.m").read_text()
kw = replace_once(
    kw,
    "        unsigned timeoutSeconds = 60;",
    "        unsigned timeoutSeconds = 120;",
    "krw timeoutSeconds",
)
(base / "krw.m").write_text(kw)

# 3) lara_terminus.m: clean stale trigger files and surface KASLR progress on UI bar.
lt = (base / "lara_terminus.m").read_text()

lt = replace_once(
    lt,
    "    lara_ds_progress(0.02);\n"
    "    TerminusLog(@\"[terminus] starting krw_init\");\n"
    "\n"
    "    krw_log_block_t logger = ^(NSString *line) {\n"
    "        TerminusLog(line);\n"
    "    };",
    "    // Remove stale LZFSE trigger files left behind by jetsam-killed runs.\n"
    "    NSString *docs = NSSearchPathForDirectoriesInDomains(\n"
    "        NSDocumentDirectory, NSUserDomainMask, YES).firstObject;\n"
    "    for (NSString *f in [[NSFileManager defaultManager]\n"
    "            contentsOfDirectoryAtPath:docs error:nil]) {\n"
    "        if ([f hasPrefix:@\"lzfse_short_block.\"]) {\n"
    "            [[NSFileManager defaultManager] removeItemAtPath:\n"
    "                [docs stringByAppendingPathComponent:f] error:nil];\n"
    "        }\n"
    "    }\n"
    "\n"
    "    lara_ds_progress(0.02);\n"
    "    TerminusLog(@\"[terminus] starting krw_init\");\n"
    "\n"
    "    __block double lastKaslrProgress = 0.05;\n"
    "    krw_log_block_t logger = ^(NSString *line) {\n"
    "        TerminusLog(line);\n"
    "        if ([line containsString:@\"KASLR DISCLOSURE starting\"]) {\n"
    "            TerminusLog(@\"[terminus] gentle KASLR running (<=2GB squeeze, >=1.25GB free headroom, throttled LZFSE); may take 10-120s\");\n"
    "            lara_ds_progress(0.05);\n"
    "        } else if ([line hasPrefix:@\"    \"] &&\n"
    "                   [line containsString:@\" with a frame chain  \"]) {\n"
    "            NSString *trimmed = [line stringByTrimmingCharactersInSet:\n"
    "                NSCharacterSet.whitespaceCharacterSet];\n"
    "            double elapsed = trimmed.doubleValue;\n"
    "            if (elapsed > 0) {\n"
    "                double p = 0.05 + MIN(elapsed / 120.0, 1.0) * 0.35;\n"
    "                if (p > lastKaslrProgress) {\n"
    "                    lastKaslrProgress = p;\n"
    "                    lara_ds_progress(p);\n"
    "                }\n"
    "            }\n"
    "        } else if ([line containsString:@\"KASLR RESOLVED\"] ||\n"
    "                   [line containsString:@\"KASLR CACHE HIT\"]) {\n"
    "            if (lastKaslrProgress < 0.5) {\n"
    "                lastKaslrProgress = 0.5;\n"
    "                lara_ds_progress(0.5);\n"
    "            }\n"
    "        }\n"
    "    };",
    "lara_terminus logger block",
)

(base / "lara_terminus.m").write_text(lt)
print("ALL PATCHES APPLIED OK")
