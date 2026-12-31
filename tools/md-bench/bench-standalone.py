#!/usr/bin/env python3
"""Standalone md_create benchmark — measures current header against saved baseline numbers."""
import argparse
import json
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

HARNESS = r'''
#include <lib/grim/logger.h>
#include "parser.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static u8* read_file(const char* path, u32* length) {
    FILE* f = fopen(path, "rb");
    if (!f) { perror(path); exit(1); }
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fseek(f, 0, SEEK_SET);
    u8* buf = malloc(size + 1);
    if (fread(buf, 1, size, f) != (size_t)size) { perror("read"); exit(1); }
    fclose(f);
    *length = (u32)size;
    return buf;
}

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

int main(int argc, char** argv) {
    if (argc < 3) { fprintf(stderr, "usage: %s <input> <rounds>\n", argv[0]); return 1; }
    u32 length;
    u8* bytes = read_file(argv[1], &length);
    int rounds = atoi(argv[2]);

    DocPiece piece = {.bytes = bytes, .length = length};
    DocView source = {.pieces = &piece, .count = 1, .total_length = length};

    Arena arena = arena_create();
    ScratchArena scratch = scratch_create();

    // Warmup
    for (int i = 0; i < 3; i++) {
        arena.len = 0; scratch.len = 0;
        MdState s = md_create(&source, &arena, &scratch);
        (void)s;
    }

    double best = 1e30;
    double total_cpu = 0;
    for (int r = 0; r < rounds; r++) {
        arena.len = 0; scratch.len = 0;
        struct timespec start, end;
        clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &start);
        MdState s = md_create(&source, &arena, &scratch);
        clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &end);
        double elapsed = (end.tv_sec - start.tv_sec) + (end.tv_nsec - start.tv_nsec) / 1e9;
        total_cpu += elapsed;
        if (elapsed < best) best = elapsed;
        (void)s;
    }

    double avg = total_cpu / rounds;
    double gb_best = (length / 1e9) / best;
    double gb_avg = (length / 1e9) / avg;
    printf("%.3f %.3f %u\n", gb_best, gb_avg, length);
    return 0;
}
'''


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--rounds", type=int, default=11)
    parser.add_argument("--baseline", type=Path, help="JSON file with baseline numbers")
    parser.add_argument("--save", type=Path, help="Save results to JSON")
    args = parser.parse_args()

    out = Path(tempfile.mkdtemp(prefix="md-standalone-bench-"))
    (out / "parser.h").write_bytes((ROOT / "src/lib/md/md_parser_scratch.h").read_bytes())
    (out / "bench.c").write_text(HARNESS)

    common = ["-O3", "-g", "-march=x86-64-v3", "-I" + str(out), "-I" + str(ROOT / "src"),
              "-DWAYLAND", str(out / "bench.c"), "-lwayland-client", "-lvulkan", "-lm"]

    results = {}
    for compiler in ["clang", "gcc"]:
        binary = out / compiler
        r = subprocess.run([compiler, *common, "-o", str(binary)],
                           capture_output=True, text=True)
        if r.returncode:
            print(f"{compiler} build failed:\n{r.stderr}", file=sys.stderr)
            sys.exit(1)

        for inp in args.inputs:
            r = subprocess.run([str(binary), str(inp), str(args.rounds)],
                              capture_output=True, text=True)
            if r.returncode:
                print(f"{compiler} run failed on {inp}:\n{r.stderr}", file=sys.stderr)
                sys.exit(1)
            best, avg, size = r.stdout.strip().split()
            key = f"{compiler}/{inp.name}"
            results[key] = {"best_gbps": float(best), "avg_gbps": float(avg), "size": int(size)}
            print(f"{key}: best={float(best):.3f} GB/s avg={float(avg):.3f} GB/s")

    if args.save:
        args.save.write_text(json.dumps(results, indent=2))

    if args.baseline:
        baseline = json.loads(args.baseline.read_text())
        print("\n=== Comparison vs baseline ===")
        print(f"{'Input':<30} {'Base':>8} {'New':>8} {'Delta':>8}")
        for key, new in results.items():
            if key in baseline:
                old = baseline[key]["best_gbps"]
                delta = (new["best_gbps"] - old) / old * 100
                print(f"{key:<30} {old:>8.3f} {new['best_gbps']:>8.3f} {delta:>+7.1f}%")

    print(f"\nLogs: {out}")


if __name__ == "__main__":
    main()
