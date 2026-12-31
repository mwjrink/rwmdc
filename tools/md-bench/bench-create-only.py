#!/usr/bin/env python3
"""Benchmark md_create in isolation — extracts everything up to end of md_create, times it."""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Reuse the function extractor from compare.py
sys.path.insert(0, str(ROOT / "tools/md-bench"))
from compare import function

HARNESS = r'''
#include <lib/grim/logger.h>
#include "create-only.h"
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
    for (int i = 0; i < 5; i++) {
        arena.len = 0; scratch.len = 0;
        MdState s = md_create(&source, &arena, &scratch);
        (void)s;
    }

    double best = 1e30, total = 0;
    for (int r = 0; r < rounds; r++) {
        arena.len = 0; scratch.len = 0;
        struct timespec start, end;
        clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &start);
        MdState s = md_create(&source, &arena, &scratch);
        clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &end);
        double elapsed = (end.tv_sec - start.tv_sec) + (end.tv_nsec - start.tv_nsec) / 1e9;
        total += elapsed;
        if (elapsed < best) best = elapsed;
        (void)s;
    }

    double avg = total / rounds;
    printf("%.4f %.4f %u %u %u\n", (length/1e9)/best, (length/1e9)/avg, length,
           0, 0);
    return 0;
}
'''

ASSERT_H = '''#if defined(STATIC_ASSERT)
#pragma push_macro("assert")
#include_next <assert.h>
#pragma pop_macro("assert")
#else
#include_next <assert.h>
#endif
'''


def extract_create_only(source_path):
    source = source_path.read_text()
    _, end = function(source)
    return source[:end] + "\n"


def bench(header_path, inputs, rounds, compiler):
    out = Path(tempfile.mkdtemp(prefix=f"md-create-bench-{compiler}-"))
    (out / "create-only.h").write_text(extract_create_only(header_path))
    (out / "assert.h").write_text(ASSERT_H)
    (out / "bench.c").write_text(HARNESS)

    common = ["-O3", "-g", "-march=x86-64-v3", "-I" + str(out), "-I" + str(ROOT / "src"),
              "-DWAYLAND", str(out / "bench.c"), "-lwayland-client", "-lvulkan", "-lm"]
    binary = out / "bench"
    r = subprocess.run([compiler, *common, "-o", str(binary)], capture_output=True, text=True)
    if r.returncode:
        print(f"{compiler} build failed:\n{r.stderr}", file=sys.stderr)
        sys.exit(1)

    results = {}
    for inp in inputs:
        best_of_runs = 0.0
        for trial in range(3):
            r = subprocess.run([str(binary), str(inp), str(rounds)], capture_output=True, text=True)
            if r.returncode:
                print(f"run failed on {inp}:\n{r.stderr}", file=sys.stderr)
                sys.exit(1)
            best_gbps = float(r.stdout.strip().split()[0])
            if best_gbps > best_of_runs:
                best_of_runs = best_gbps
        results[inp.name] = best_of_runs
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--rounds", type=int, default=15)
    parser.add_argument("--header", type=Path, default=ROOT / "src/lib/md/md_parser_scratch.h")
    parser.add_argument("--baseline-header", type=Path)
    parser.add_argument("--save", type=Path)
    args = parser.parse_args()

    all_results = {}
    for compiler in ["clang", "gcc"]:
        print(f"\n=== {compiler} ===")
        results = bench(args.header, args.inputs, args.rounds, compiler)
        for name, gbps in results.items():
            print(f"  {name:<20} {gbps:.3f} GB/s")
            all_results[f"{compiler}/{name}"] = gbps

    if args.baseline_header:
        print(f"\n=== Baseline ({args.baseline_header.name}) ===")
        baseline_results = {}
        for compiler in ["clang", "gcc"]:
            results = bench(args.baseline_header, args.inputs, args.rounds, compiler)
            for name, gbps in results.items():
                baseline_results[f"{compiler}/{name}"] = gbps

        print(f"\n=== Delta (new vs baseline) ===")
        print(f"{'Input':<30} {'Base':>8} {'New':>8} {'Delta':>8}")
        for key, new_val in all_results.items():
            if key in baseline_results:
                old_val = baseline_results[key]
                delta = (new_val - old_val) / old_val * 100
                print(f"{key:<30} {old_val:>8.3f} {new_val:>8.3f} {delta:>+7.1f}%")

    if args.save:
        args.save.write_text(json.dumps(all_results, indent=2))


if __name__ == "__main__":
    main()
