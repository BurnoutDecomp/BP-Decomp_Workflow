"""Unit tests for byte-match guardrails: dwarf, lint, check, dossier/diagnose, and worker.

Pure Python (runs in Linux CI with no XDK, no ARTIST image, and no local DecFIGS tree):
    python -m pytest tools/bytematch/test_guardrails.py -q
"""
from __future__ import annotations

import struct
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import check  # noqa: E402
import compare as compare_mod  # noqa: E402
import dossier  # noqa: E402
import dwarf  # noqa: E402
import lint  # noqa: E402
import worker  # noqa: E402


# --------------------------------------------------------------------------- dwarf.py
SAMPLE_DWARF = """
namespace BrnGui {
\t// BrnOnlineNews.cpp:20
\textern const char * KAC_APT_STATE_FORMAT;

\t// BrnOnlineNews.cpp:25
\tfloat32_t KF_LOCAL_TUNABLE;
}

void BrnGui::OnlineNews::ShowText() {
\t// This is not intended to be complete source code - just some variable hints. Consult a decompiler.
\tTextField::ResetScroll(/* parameters */);
\t{
\t\t// BrnOnlineNews.cpp:523
\t\tGuiAutosaveRequestEvent lAutoSaveEvent;

\t\tGuiCache::GetMenuOptionsData(/* parameters */);
\t}
\tOptionsDataProfile::SetUnreadNews(/* parameters */);
}

void BrnGui::OnlineNews::NoScopes(int32_t  liMode) {
\t// This is not intended to be complete source code - just some variable hints. Consult a decompiler.
\tint32_t liCount;
\tResourcePtr<CgsContainers::Dictionary<ICE::ICETakeData> >::ICETakeDictionary * lpTakeDictionary;
}
"""


def test_parse_dwarfdump_extracts_locals_calls_blocks_and_file_vars():
    fns, fvars = dwarf.parse_dwarfdump_text(SAMPLE_DWARF, "BrnOnlineNews.cpp")
    by_name = {f.name: f for f in fns}
    show = by_name["BrnGui::OnlineNews::ShowText"]
    assert show.allowed_local_names == {"lAutoSaveEvent"}
    assert show.nested_blocks == 1
    assert show.locals[0].file == "BrnOnlineNews.cpp" and show.locals[0].line == 523
    assert "TextField::ResetScroll" in show.calls
    assert "OptionsDataProfile::SetUnreadNews" in show.calls

    noscopes = by_name["BrnGui::OnlineNews::NoScopes"]
    assert noscopes.allowed_local_names == {"liMode", "liCount", "lpTakeDictionary"}
    assert noscopes.nested_blocks == 0

    var_map = {v.name: v for v in fvars}
    assert var_map["KAC_APT_STATE_FORMAT"].extern is True
    assert var_map["KF_LOCAL_TUNABLE"].extern is False


def test_lookup_function_falls_back_to_compile_unity_dump(tmp_path):
    (tmp_path / "_compile").mkdir()
    (tmp_path / "_compile" / "BrnGuiOnlineScreenUnity.cpp").write_text(SAMPLE_DWARF, encoding="utf-8")
    found = dwarf.lookup_function("BrnGui::OnlineNews::ShowText", source_rel="src/GameSource/Gui/BrnOnlineNews.cpp",
                                  dwarf_root=tmp_path)
    assert len(found) == 1
    assert found[0].allowed_local_names == {"lAutoSaveEvent"}


# --------------------------------------------------------------------------- lint.py
def test_lint_blocks_directives_pragmas_asm_volatiles_casts_and_fakematch():
    code = "\n".join([
        "__forceinline void Foo() {",
        "    volatile int x = 0;",
        "    __asm { nop }",
        "    #pragma optimize(\"s\", on)",
        "    char* p = const_cast<char*>(\"hi\");",
        "    int y = *(int*)(p + 8);",
        "    goto done;",
        "    // FAKEMATCH: forced local",
        "done:",
        "    sub_82123456();",
        "}",
    ])
    viols = lint.lint_file_diff("src/GameSource/Gui/Foo.cpp", code, set(range(1, 12)), profile="strict")
    rules = {v.rule for v in viols}
    assert {
        "inline_directive", "volatile_added", "inline_asm", "pragma_codegen",
        "unsafe_cast", "offset_hack", "goto_added", "fakematch_forbidden", "ida_placeholder",
    } <= rules


def test_lint_allows_assembly_only_with_its_artist_address():
    path, body = "src/SDKs/Packages/Foo.cpp", "    __emit(0x7D8000A6);\n"
    rules = lambda code, **k: {v.rule for v in lint.lint_file_diff(path, code, set(range(1, code.count("\n") + 1)), **k)}
    cited = "    // ARTIST 0x82AD20F4: mfmsr, which the compiler never makes and has no intrinsic for.\n" + body
    assert "inline_asm" in rules(body)
    assert "inline_asm" in rules("    // a trap\n" + body)
    assert "inline_asm" not in rules(cited)
    assert "inline_asm" in rules(cited, profile="strict")


def test_lint_allows_d13_exception_and_cited_directive_in_standard_mode():
    d13_code = "#define CGS_JOB_ASSERT_BREAK() do { __emit(0x7D8000A6); } while (0)\n"
    viols = lint.lint_file_diff(lint.D13_ALLOWED_PATH, d13_code, {1}, profile="standard")
    assert "inline_asm" not in {v.rule for v in viols}

    cited = "// ARTIST 0x82898F4C inlines ResetNetworkTime (no out-of-line copy)\n__forceinline void ResetNetworkTime() {}\n"
    viols_std = lint.lint_file_diff("src/GameShared/Time.cpp", cited, {1, 2}, profile="standard")
    assert not viols_std
    viols_strict = lint.lint_file_diff("src/GameShared/Time.cpp", cited, {1, 2}, profile="strict")
    assert {v.rule for v in viols_strict} == {"inline_directive"}


def test_lint_blocks_broken_asserts_lone_backslashes_and_uncited_floats():
    code = "\n".join([
        'static const char KAC_ARTIST_ASSERT_FILE[] = "d:\\p4\\b5_main\\Foo.cpp";',
        'CGS_ASSERT_MESSAGE_AT(ok, "bad", __FILE__, 10);',
        'CGS_ASSERT_AT(ok, "bad", __FILE__, 11);',
        '#line 12 "Foo.cpp"',
        'if (gpDebugPrint != 0) *gpDebugPrint << "x";',
        'float f = 0.0054931641f;',
        '// 0x82001234',
        'float g = 0.0054931641f;',
        'float z = 0.5f;',
    ])
    viols = lint.lint_file_diff("src/GameSource/Gui/Bar.cpp", code, set(range(1, 10)), profile="standard")
    by_line = {}
    for v in viols:
        by_line.setdefault(v.line, set()).add(v.rule)
    assert {"assert_file_array", "lone_backslash_path"} <= by_line[1]
    assert "retired_assert" in by_line[2]
    assert "assert_uses_file_macro" in by_line[3]
    assert "hash_line_forbidden" in by_line[4]
    assert "debug_print_null_guard" in by_line[5]
    assert "uncited_float_constant" in by_line[6]
    assert 8 not in by_line   # cited on line 7
    assert 9 not in by_line   # 0.5f is trivial


def test_lone_backslash_path_ignores_escaped_quotes_and_catches_inner_backslashes():
    # net r36: an escaped quote right after "%d:" is a format string, not a drive path.
    assert not lint._has_lone_backslash_path(r'Log(5, name, "%d:\"%hs\" located at %d.%d", i, s);')
    assert not lint._has_lone_backslash_path(r'const char* p = "..\\..\\Game";')
    assert not lint._has_lone_backslash_path(r'const char* p = "d:\\p4\\b5_main\\Foo.cpp";')
    # a single backslash anywhere in a path literal is still a broken path
    assert lint._has_lone_backslash_path(r'const char* p = "d:\p4\b5_main";')
    assert lint._has_lone_backslash_path(r'const char* p = "d:\\p4\b5_main";')
    assert lint._has_lone_backslash_path(r'const char* p = "..\Game";')
    # a literal after an escaped quote is still read as its own literal
    assert lint._has_lone_backslash_path(r'f("say \"hi\"", "c:\temp");')


def test_lint_enforces_dwarf_d20_locals_extra_scopes_and_removed_constants(tmp_path):
    (tmp_path / "GameSource" / "Gui").mkdir(parents=True)
    (tmp_path / "GameSource" / "Gui" / "BrnOnlineNews.cpp").write_text(SAMPLE_DWARF, encoding="utf-8")

    code = "\n".join([
        "void BrnGui::OnlineNews::ShowText() {",
        "    TextField& lrNewsText = mNewsText;",
        "    GuiAutosaveRequestEvent lAutoSaveEvent;",
        "}",
        "void BrnGui::OnlineNews::NoScopes(int32_t liMode) {",
        "    int32_t liCount = 0;",
        "    {",
        "        liCount += liMode;",
        "    }",
        "}",
    ])
    viols = lint.lint_file_diff(
        "src/GameSource/Gui/BrnOnlineNews.cpp",
        code,
        added_lines={2, 3, 6, 7},
        removed_lines=['const char* KAC_APT_STATE_FORMAT = "apt_%d";'],
        profile="strict",
        dwarf_root=tmp_path,
    )
    rules = {(v.line, v.rule) for v in viols}
    assert (2, "dwarf_undeclared_local") in rules
    assert (3, "dwarf_undeclared_local") not in rules   # lAutoSaveEvent is in DWARF
    assert (6, "dwarf_undeclared_local") not in rules   # liCount is in DWARF
    assert (7, "dwarf_extra_scope") in rules            # NoScopes has 0 nested blocks in DWARF
    assert (1, "dwarf_removed_constant") in rules       # KAC_APT_STATE_FORMAT removed


def test_artist_evidence_answers_none_when_the_image_raises_systemexit():
    # CI has no ARTIST image file: x360rd raises SystemExit on import, which `except Exception`
    # missed, and every byte-match CI run failed from 2026-12-07 21:19 until this fix.
    class NoImage:
        by_name = {"BrnGui::Foo::Bar": [0x82300000]}

        def bytes(self, address, length):
            raise SystemExit("x360rd: no image")

        def size(self, address):
            return 64, None

    ev = lint.ArtistEvidence(NoImage())
    assert ev.holds_float(0x82001CC0, 0.5) is None          # a data address
    assert ev.holds_float(0x82300010, 0.5) is None          # a code address (load site)
    assert ev.assert_lines("BrnGui::Foo::Bar") is None


def test_lint_allows_function_static_that_cites_artists_init_guard(tmp_path):
    # gui r33: the X360 build guards a function-local static the older PS3 DWARF does not list;
    # ARTIST decides what exists, so a static whose comment cites ARTIST's guard is not a D20 invention.
    (tmp_path / "GameSource" / "Gui").mkdir(parents=True)
    (tmp_path / "GameSource" / "Gui" / "BrnOnlineNews.cpp").write_text(SAMPLE_DWARF, encoding="utf-8")
    code = "\n".join([
        "void BrnGui::OnlineNews::ShowText() {",
        "    // ARTIST guards it (flag 0x82FB373C tested at 0x8244B3E8, value 0x82FB3738).",
        "    static const f32 lfScale = 1.0f / (1.0f - 0.75f);",
        "    static const f32 lfOther = 2.0f;",
        "    // ARTIST 0x8244B3E8 uses it",
        "    int32_t liPlain = 0;",
        "    GuiAutosaveRequestEvent lAutoSaveEvent;",
        "}",
    ])
    viols = lint.lint_file_diff("src/GameSource/Gui/BrnOnlineNews.cpp", code, added_lines={2, 3, 4, 5, 6},
                                profile="strict", dwarf_root=tmp_path)
    undeclared = {v.line for v in viols if v.rule == "dwarf_undeclared_local"}
    assert 3 not in undeclared   # a guarded static cited to ARTIST's guard
    assert 4 in undeclared       # a static with no guard citation is still an invention
    assert 6 in undeclared       # a cited plain local is not a guarded static


def test_lint_enforces_strict_header_and_scope_locks():
    viols_hdr = lint.lint_file_diff("src/GameSource/Gui/Foo.h", "int x;\n", {1}, profile="strict")
    assert {v.rule for v in viols_hdr} == {"header_edit_forbidden"}

    viols_new_hdr = lint.lint_file_diff("vendor/renderware/include/SystemNew2.h", "int x;\n", {1},
                                        is_new_file=True, profile="strict")
    assert {v.rule for v in viols_new_hdr} == {"new_header_forbidden"}

    viols_scope = lint.lint_file_diff("src/GameSource/World/Other.cpp", "int x;\n", {1},
                                      profile="standard", scope_patterns=["src/GameSource/Gui/"])
    assert {v.rule for v in viols_scope} == {"out_of_scope"}

    viols_pc = lint.lint_file_diff("src/pc/Host.cpp", "int x;\n", {1}, profile="standard")
    assert {v.rule for v in viols_pc} == {"pc_path_forbidden"}


# --------------------------------------------------------------------------- check.py
def test_check_detects_regressions_vanished_symbols_moved_copies_sdk_reimpl_and_unverified():
    committed = {
        "src/A.cpp": {
            "source": "src/A.cpp",
            "functions": [
                {"artist": "82100000", "name": "Foo::ExactStay", "status": "exact", "score": 100.0, "size": 16},
                {"artist": "82100010", "name": "Foo::Regressed", "status": "exact", "score": 100.0, "size": 16},
                {"artist": "82100020", "name": "Foo::Vanished", "status": "exact", "score": 100.0, "size": 16},
                {"artist": "82100030", "name": "Foo::MovedToUnity", "status": "exact", "score": 100.0, "size": 16},
                {"artist": "82100040", "name": "Foo::Gained", "status": "nonmatching", "score": 80.0, "size": 20},
            ],
        },
        "src/Unity.cpp": {
            "source": "src/Unity.cpp",
            "functions": [
                {"artist": "82100030", "name": "Foo::MovedToUnity", "status": "exact", "score": 100.0, "size": 16},
            ],
        },
    }
    measured = {
        "src/A.cpp": [
            {"artist": "82100000", "name": "Foo::ExactStay", "status": "exact", "score": 100.0, "size": 16},
            {"artist": "82100010", "name": "Foo::Regressed", "status": "nonmatching", "score": 90.0, "size": 16},
            {"artist": "82100040", "name": "Foo::Gained", "status": "exact", "score": 100.0, "size": 20, "calls_unverified": 1},
            {"artist": "82999900", "name": "XdkLib::Helper", "status": "exact", "score": 100.0, "size": 12},
        ]
    }
    rep = check.evaluate_results(
        measured, committed,
        universe_categories={"82999900": "sdk"},
        strict_verify=False,
    )
    assert not rep.passed
    assert [g["artist"] for g in rep.gains] == ["82100040", "82999900"]
    assert {(r["artist"], r["kind"]) for r in rep.regressions} == {
        ("82100010", "regressed"),
        ("82100020", "no_longer_defined"),
    }
    assert [m["artist"] for m in rep.moved] == ["82100030"]
    assert [s["artist"] for s in rep.sdk_reimpls] == ["82999900"]
    assert [n["artist"] for n in rep.needs_review] == ["82100040"]

    rep_strict = check.evaluate_results(measured, committed, strict_verify=True)
    assert ("82100040", "strict_verify_unverified") in {(r["artist"], r["kind"]) for r in rep_strict.regressions}


def test_check_allows_exact_copies_of_shared_sdk_header_inlines_only():
    shared, rare = "821F0000", "82999900"
    committed = {
        f"src/Holder{i}.cpp": {
            "source": f"src/Holder{i}.cpp",
            "functions": [{"artist": shared, "name": "`vector constructor iterator'",
                           "status": "exact", "score": 100.0, "size": 96}],
        }
        for i in range(check.SHARED_SDK_MIN_HOLDERS)
    }
    committed["src/Rare.cpp"] = {
        "source": "src/Rare.cpp",
        "functions": [{"artist": rare, "name": "XdkLib::Helper", "status": "exact", "score": 100.0, "size": 12}],
    }
    committed["src/A.cpp"] = {"source": "src/A.cpp", "functions": []}
    cats = {shared: "sdk", rare: "sdk"}

    # A compiler-emitted exact copy of an SDK header inline that many records hold: allowed, reported.
    measured = {"src/A.cpp": [
        {"artist": shared, "name": "`vector constructor iterator'", "status": "exact", "score": 100.0, "size": 96},
    ]}
    rep = check.evaluate_results(measured, committed, universe_categories=cats)
    assert rep.passed and not rep.sdk_reimpls
    assert [(s["artist"], s["holders"]) for s in rep.sdk_shared] == [(shared, check.SHARED_SDK_MIN_HOLDERS)]

    # A new definition of an SDK function few records hold: still a reimplementation.
    measured = {"src/A.cpp": [
        {"artist": rare, "name": "XdkLib::Helper", "status": "exact", "score": 100.0, "size": 12},
    ]}
    rep = check.evaluate_results(measured, committed, universe_categories=cats)
    assert not rep.passed and [s["artist"] for s in rep.sdk_reimpls] == [rare]

    # A non-exact copy of even a shared SDK function: still blocked.
    measured = {"src/A.cpp": [
        {"artist": shared, "name": "`vector constructor iterator'", "status": "nonmatching", "score": 90.0, "size": 96},
    ]}
    rep = check.evaluate_results(measured, committed, universe_categories=cats)
    assert not rep.passed and [s["artist"] for s in rep.sdk_reimpls] == [shared]

    # Another overload of a shared header inline, paired to the address by name only: allowed.
    for rec in committed.values():
        for row in rec["functions"]:
            if row["artist"] == shared:
                row["symbol"] = "??0VecFloat@vpu@math@rw@@QAA@ABM@Z"
    measured = {"src/A.cpp": [
        {"artist": shared, "name": "rw::math::vpu::VecFloat::VecFloat", "status": "nonmatching",
         "score": 33.3, "size": 8, "symbol": "??0VecFloat@vpu@math@rw@@QAA@U__vector4@@@Z"},
    ]}
    rep = check.evaluate_results(measured, committed, universe_categories=cats)
    assert rep.passed and [s["other_overload"] for s in rep.sdk_shared] == ["??0VecFloat@vpu@math@rw@@QAA@U__vector4@@@Z"]

    # The same overload as the holders but not exact: still blocked.
    measured["src/A.cpp"][0]["symbol"] = "??0VecFloat@vpu@math@rw@@QAA@ABM@Z"
    rep = check.evaluate_results(measured, committed, universe_categories=cats)
    assert not rep.passed and [s["artist"] for s in rep.sdk_reimpls] == [shared]


def test_check_reports_an_overload_swap_as_moved_only_when_the_old_symbol_is_gone():
    addr, name = "821F0DD8", "rw::math::vpu::Vector3::Vector3"
    old_sym, other_sym = "??0Vector3@vpu@math@rw@@QAA@MMM@Z", "??0Vector3@vpu@math@rw@@QAA@U__vector4@@@Z"
    committed = {
        "src/A.cpp": {"source": "src/A.cpp", "functions": [
            {"artist": addr, "name": name, "status": "exact", "score": 100.0, "size": 40, "symbol": old_sym}]},
        "src/Holder.cpp": {"source": "src/Holder.cpp", "functions": [
            {"artist": addr, "name": name, "status": "exact", "score": 100.0, "size": 40, "symbol": old_sym}]},
    }
    swapped = {"artist": addr, "name": name, "status": "nonmatching", "score": 16.7, "size": 40, "symbol": other_sym}

    # The object stopped defining the held overload; the measurer paired another one: moved.
    rep = check.evaluate_results({"src/A.cpp": [dict(swapped)]}, committed)
    assert rep.passed and [(m["artist"], m["other_overload"]) for m in rep.moved] == [(addr, other_sym)]

    # The held overload is still defined here (unpaired): a real regression of the paired row.
    measured = {"src/A.cpp": [dict(swapped), {"status": "unpaired", "symbol": old_sym, "size": 40}]}
    rep = check.evaluate_results(measured, committed)
    assert not rep.passed and [r["artist"] for r in rep.regressions] == [addr]

    # No other object holds the address exact: a real regression.
    del committed["src/Holder.cpp"]
    rep = check.evaluate_results({"src/A.cpp": [dict(swapped)]}, committed)
    assert not rep.passed and [r["artist"] for r in rep.regressions] == [addr]

    # Same symbol, now nonmatching: a real regression.
    committed["src/Holder.cpp"] = {"source": "src/Holder.cpp", "functions": [
        {"artist": addr, "name": name, "status": "exact", "score": 100.0, "size": 40, "symbol": old_sym}]}
    rep = check.evaluate_results({"src/A.cpp": [dict(swapped, symbol=old_sym)]}, committed)
    assert not rep.passed and [r["artist"] for r in rep.regressions] == [addr]


# --------------------------------------------------------------------------- dossier.py diagnostics
def test_diagnose_diff_identifies_yoda_cr0_signedness_frame_and_d18_swaps():
    # 1. Yoda compare + signedness + frame + /Os cr0
    ours_dis = ["stwu r1, -0x50(r1)", "cmplwi cr6, r3, 0", "cntlzw r3, r3", "blr"]
    theirs_dis = ["stwu r1, -0x60(r1)", "cmpwi r3, 0", "addi r11, r3, 0", "cntlzw r3, r11", "blr"]
    res = compare_mod.Result("nonmatching", 50.0, 16, 20)
    hints = dossier.diagnose_diff([0] * 4, [0] * 5, ours_dis, theirs_dis, res)
    kinds = {h["kind"] for h in hints}
    assert {"FRAME_DELTA", "SIZE_OPT_CR0", "YODA_COMPARE"} <= kinds

    # 2. Pure commutative swap (D18)
    ours_c = ["fadds f1, f1, f2", "blr"]
    theirs_c = ["fadds f1, f2, f1", "blr"]
    res_c = compare_mod.Result("nonmatching", 80.0, 8, 8)
    hints_c = dossier.diagnose_diff([0, 1], [2, 1], ours_c, theirs_c, res_c)
    assert "COMMUTATIVE_SWAP_D18" in {h["kind"] for h in hints_c}

    # 3. VMX128 detector
    assert dossier.has_vmx128([0x1000000A])          # opcode 4 (VMX)
    assert not dossier.has_vmx128([0x38600000, 0x4E800020])


# --------------------------------------------------------------------------- worker.py
def test_worker_filter_candidates_small_and_assert_only():
    summary = {
        "area_names": ["GameSource/Gui", "GameSource/Physics"],
        "sources": ["src/GameSource/Gui/A.cpp", "src/GameSource/Gui/B.h", "src/GameSource/Physics/C.cpp"],
        "functions": [
            ["82100000", "Gui::GoodSmall", 240, "nonmatching", 88.5, 0, 0, 0, -1],
            ["82100100", "Gui::TooBig", 1500, "nonmatching", 92.0, 0, 0, 0, -1],
            ["82100200", "Gui::HeaderFn", 120, "nonmatching", 95.0, 1, 0, 0, -1],
            ["82100300", "Gui::AssertOnly", 300, "nonmatching", 99.0, 0, 0, 0, -1],
            ["82100400", "Phys::HasUnverified", 200, "nonmatching", 91.0, 2, 0, 1, -1],
        ],
    }
    records = [
        {
            "source": "src/GameSource/Gui/A.cpp",
            "functions": [
                {"artist": "82100000", "status": "nonmatching", "score": 88.5, "size": 240, "artist_size": 240},
                {"artist": "82100300", "status": "nonmatching", "score": 99.0, "size": 300, "artist_size": 300,
                 "first_diff": 24, "data_wrong": [{"at": 24, "symbol": "??_C@_05@abc@", "ours": "a", "artist": "b"}]},
            ],
        },
        {
            "source": "src/GameSource/Physics/C.cpp",
            "functions": [
                {"artist": "82100400", "status": "nonmatching", "score": 91.0, "size": 200, "artist_size": 200,
                 "calls_unverified": 1},
            ],
        },
    ]
    small = worker.filter_candidates(summary, records, tier="small", min_score=75.0, max_size=800)
    assert [c["artist"] for c in small] == ["82100300", "82100000"]  # skips TooBig, HeaderFn, HasUnverified

    assert_only = worker.filter_candidates(summary, records, tier="assert-only")
    assert [c["artist"] for c in assert_only] == ["82100300"]


def test_worker_evaluate_try_step_enforces_edit_radius_lint_and_auto_revert():
    base = "void Foo::Bar() {\n    int x = 1;\n}\n"
    hacky = "void Foo::Bar() {\n    volatile int x = 1;\n}\n"
    clean = "void Foo::Bar() {\n    int x = 2;\n}\n"

    # 1. Dirty unrelated file triggers edit_radius rejection without burning attempts
    act, st, viols = worker.evaluate_try_step(
        source="src/Foo.cpp", baseline_text=base, current_text=clean,
        dirty_files=["src/Foo.cpp", "src/Foo.h"], state={"attempts": 0, "consecutive_lint_fails": 0},
    )
    assert act == "edit_radius" and viols[0].rule == "edit_radius_violation"

    # 2. First lint failure warns; second consecutive lint failure triggers auto_revert_lint
    act1, st1, _ = worker.evaluate_try_step(
        source="src/Foo.cpp", baseline_text=base, current_text=hacky,
        dirty_files=["src/Foo.cpp"], state={"attempts": 0, "consecutive_lint_fails": 0},
        max_attempts=5, max_lint_fails=2, profile="strict",
    )
    assert act1 == "lint_fail" and st1["attempts"] == 1 and st1["consecutive_lint_fails"] == 1

    act2, st2, _ = worker.evaluate_try_step(
        source="src/Foo.cpp", baseline_text=base, current_text=hacky,
        dirty_files=["src/Foo.cpp"], state=st1,
        max_attempts=5, max_lint_fails=2, profile="strict",
    )
    assert act2 == "auto_revert_lint" and st2["attempts"] == 2

    # 3. Clean edit resets consecutive_lint_fails and proceeds
    act3, st3, viols3 = worker.evaluate_try_step(
        source="src/Foo.cpp", baseline_text=base, current_text=clean,
        dirty_files=["src/Foo.cpp"], state=st1,
        max_attempts=5, max_lint_fails=2, profile="strict",
    )
    assert act3 == "proceed" and not viols3 and st3["consecutive_lint_fails"] == 0


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def _repo(tmp_path):
    """A throwaway repository: no global hooks, no line-ending conversion."""
    hooks = tmp_path / ".no-hooks"
    hooks.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "core.hooksPath", str(hooks))
    return repo


def test_lint_reads_the_whole_evidence_comment_block_above_a_directive():
    code = "\n".join([
        "// __forceinline (D19 verified baseline): ARTIST 0x82898F4C, 0x8289903C and 0x828990A4",
        "// expand it at every caller and hold no out-of-line copy.",
        "// Under plain `inline` the XDK keeps a call in the three members.",
        "// Tried without effect: the keyword, the definition order,",
        "// the unity member order, a single call site.",
        "__forceinline void TimeManager::ResetNetworkTime()",
    ]) + "\n"
    viols = lint.lint_file_diff("src/GameShared/Time.h", code, {6}, profile="standard")
    assert "inline_directive_uncited" not in {v.rule for v in viols}

    # A blank line ends the block: a citation above it does not cover the directive.
    detached = "\n".join([
        "// ARTIST 0x82898F4C", "", "// no address here", "// nor here", "// nor here", "// nor here",
        "__forceinline void F() {}",
    ]) + "\n"
    viols = lint.lint_file_diff("src/GameShared/Time.h", detached, {7}, profile="standard")
    assert "inline_directive_uncited" in {v.rule for v in viols}


    # A blank line ends the block even inside the immediate 3-line window.
    detached_near = "\n".join([
        "// ARTIST 0x82898F4C", "", "// no address here",
        "__forceinline void G() {}",
    ]) + "\n"
    viols_near = lint.lint_file_diff("src/GameShared/Time.h", detached_near, {4}, profile="standard")
    assert "inline_directive_uncited" in {v.rule for v in viols_near}


def test_lint_moved_lines_do_not_hide_added_bare_scopes(tmp_path):
    (tmp_path / "GameSource" / "Gui").mkdir(parents=True)
    (tmp_path / "GameSource" / "Gui" / "BrnOnlineNews.cpp").write_text(SAMPLE_DWARF, encoding="utf-8")
    code = "\n".join([
        "void BrnGui::OnlineNews::NoScopes(int32_t liMode) {",
        "    int32_t liCount = 0;",
        "    {",
        "        liCount += liMode;",
        "    }",
        "}",
    ]) + "\n"
    viols = lint.lint_file_diff(
        "src/GameSource/Gui/BrnOnlineNews.cpp", code, {3}, profile="strict",
        dwarf_root=tmp_path, moved_lines={"{", "}"},
    )
    assert "dwarf_extra_scope" in {v.rule for v in viols}


def test_micro_brief_instructs_begin_before_editing():
    assert "--begin" in dossier.SMALL_MODEL_MICRO_BRIEF


def test_lint_skips_lines_the_same_change_moved():
    moved = "    lfZAxis += 50.0f;"
    code = "void Foo::Bar()\n{\n" + moved + "\n    lfY += 75.0f;\n}\n"
    viols = lint.lint_file_diff("src/GameSource/Gui/Foo.h", code, {3, 4}, profile="standard",
                                moved_lines={lint.normalize_line(moved)})
    assert {v.line for v in viols if v.rule == "uncited_float_constant"} == {4}


def test_lint_git_diff_treats_a_body_moved_into_its_header_as_moved(tmp_path):
    repo = _repo(tmp_path)
    src = repo / "src" / "Gui"
    src.mkdir(parents=True)
    (src / "Foo.cpp").write_text("void Foo::Bar()\n{\n    lfZAxis += 50.0f;\n}\n", encoding="utf-8")
    (src / "Foo.h").write_text("struct Foo { void Bar(); };\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    (src / "Foo.cpp").write_text("// moved into the header\n", encoding="utf-8")
    (src / "Foo.h").write_text("struct Foo {\nvoid Bar()\n{\n    lfZAxis += 50.0f;\n}\n};\n", encoding="utf-8")
    _git(repo, "add", "-A")
    viols = lint.lint_git_diff(repo, staged=True, profile="standard")
    assert not [v for v in viols if v.rule == "uncited_float_constant"]


def test_hook_blocks_only_strict_lanes_or_when_enforcement_is_on(tmp_path):
    repo = _repo(tmp_path)
    assert lint.hook_blocks("strict", repo, environ={})
    assert not lint.hook_blocks("standard", repo, environ={})
    assert lint.hook_blocks("standard", repo, environ={"BP_BYTEMATCH_LINT": "enforce"})
    _git(repo, "config", "bytematch.lintEnforce", "true")
    assert lint.hook_blocks("standard", repo, environ={})


def test_worker_session_baseline_never_discards_uncommitted_exact_work():
    head = b"int a;\r\n"
    accepted = b"int a; // exact A\r\n"
    edited = b"int a; // exact A\r\nint b; // trying B\r\n"
    assert worker.session_baseline(head, head, None, begin=False) == (head, "head")
    assert worker.session_baseline(edited, head, accepted, begin=False) == (accepted, "accepted")
    assert worker.session_baseline(edited, head, None, begin=False) == (None, "unknown")
    assert worker.session_baseline(edited, head, None, begin=True) == (edited, "begin")
    assert worker.session_baseline(edited, None, None, begin=False) == (edited, "new_file")


def test_worker_accepted_snapshot_is_dropped_after_head_moves(tmp_path):
    repo = _repo(tmp_path)
    (repo / "a.cpp").write_bytes(b"int a;\r\n")
    _git(repo, "add", "a.cpp")
    _git(repo, "commit", "-q", "-m", "base")
    head1 = worker._head_commit(repo)
    snap = b"int a; // exact\r\n\xe9\r\n"   # CRLF and a byte that is not UTF-8
    worker.save_accepted(repo, "a.cpp", snap, head1)
    assert worker.load_accepted(repo, "a.cpp", head1, b"int a;\r\n") == snap
    # HEAD moved (a rebase) and does not hold the snapshot: it no longer describes the file.
    assert worker.load_accepted(repo, "a.cpp", "0" * 40, b"int a;\r\n") is None
    # HEAD moved because the snapshot was committed as it is: still the right revert point.
    assert worker.load_accepted(repo, "a.cpp", "0" * 40, snap) == snap


def test_worker_revert_restores_exact_bytes(tmp_path):
    (tmp_path / "a.cpp").write_bytes(b"x\r\n")
    baseline = b"int a; // \xe9t\xe9\r\nint b;\n"
    worker._revert_source(tmp_path, "a.cpp", baseline)
    assert (tmp_path / "a.cpp").read_bytes() == baseline


class _FakeEvidence:
    """ArtistEvidence's two questions, answered from fixed tables."""

    def __init__(self, floats=None, asserts=None):
        self.floats = floats or {}      # address -> value it holds (None: unreadable)
        self.asserts = asserts or {}    # function name -> assert lines

    def holds_float(self, address, value):
        if address not in self.floats:
            return False
        held = self.floats[address]
        return None if held is None else abs(held) == abs(value)

    def assert_lines(self, func_name):
        return self.asserts.get(func_name)


def test_lint_flags_a_dropped_call_dwarf_lists(tmp_path):
    (tmp_path / "GameSource" / "Gui").mkdir(parents=True)
    (tmp_path / "GameSource" / "Gui" / "BrnOnlineNews.cpp").write_text(SAMPLE_DWARF, encoding="utf-8")
    # ResetScroll's call was replaced by a hand expansion of its body.
    code = "\n".join([
        "void BrnGui::OnlineNews::ShowText() {",
        "    mNewsText.miScroll = 0;",
        "    OptionsDataProfile::SetUnreadNews(false);",
        "}",
    ]) + "\n"
    viols = lint.lint_file_diff(
        "src/GameSource/Gui/BrnOnlineNews.cpp", code, {2},
        removed_lines=["    mNewsText.ResetScroll();"], removed_at=[(2, "    mNewsText.ResetScroll();")],
        profile="standard", dwarf_root=tmp_path,
    )
    dropped = [v for v in viols if v.rule == "dwarf_call_dropped"]
    assert len(dropped) == 1 and "ResetScroll" in dropped[0].message

    # Still called (moved within the function): nothing to report.
    kept = code.replace("    mNewsText.miScroll = 0;", "    mNewsText.ResetScroll();")
    viols = lint.lint_file_diff(
        "src/GameSource/Gui/BrnOnlineNews.cpp", kept, {2},
        removed_lines=["    mNewsText.ResetScroll();"], removed_at=[(3, "    mNewsText.ResetScroll();")],
        profile="standard", dwarf_root=tmp_path,
    )
    assert not [v for v in viols if v.rule == "dwarf_call_dropped"]


def test_lint_flags_a_removed_assert_artist_still_makes():
    code = "\n".join([
        "void Foo::Bar(int liIndex)",
        "{",
        "    Use(liIndex);",
        "}",
    ]) + "\n"
    removed = '    CGS_ASSERT_AT(liIndex < 8, "liIndex", KAC_FILE, 0x9b);'
    removed_dec = '    CGS_ASSERT_AT(liIndex < 8, "liIndex", KAC_FILE, 155);'
    evidence = _FakeEvidence(asserts={"Foo::Bar": {155}})
    viols = lint.lint_file_diff("src/Foo.cpp", code, set(), removed_lines=[removed_dec],
                                removed_at=[(3, removed_dec)], evidence=evidence)
    assert [v.rule for v in viols] == ["assert_removed"]
    # A line ARTIST does not assert at (a hand-written duplicate of an accessor's own assert): fine.
    evidence = _FakeEvidence(asserts={"Foo::Bar": {200}})
    viols = lint.lint_file_diff("src/Foo.cpp", code, set(), removed_lines=[removed_dec],
                                removed_at=[(3, removed_dec)], evidence=evidence)
    assert not viols
    # Without ARTIST (CI), the check is skipped.
    viols = lint.lint_file_diff("src/Foo.cpp", code, set(), removed_lines=[removed],
                                removed_at=[(3, removed)])
    assert not viols


def test_lint_checks_a_cited_constant_against_the_image():
    code = "\n".join([
        "// 0x82001DA0",
        "float a = 0.25f;",
        "// 0x82001DA4",
        "float b = 0.75f;",
        "// 0x82001DA8 (unreadable)",
        "float c = 0.125f;",
    ]) + "\n"
    evidence = _FakeEvidence(floats={0x82001DA0: 0.25, 0x82001DA4: 0.5, 0x82001DA8: None})
    viols = lint.lint_file_diff("src/Foo.cpp", code, {2, 4, 6}, evidence=evidence)
    by_line = {v.line: v.rule for v in viols}
    assert 2 not in by_line                                  # the cited address holds 0.25
    assert by_line.get(4) == "float_citation_mismatch"       # it holds 0.5, not 0.75
    assert 6 not in by_line                                  # unreadable: no verdict
    # Without ARTIST, a citation is only checked for presence, as before.
    assert not lint.lint_file_diff("src/Foo.cpp", code, {2, 4, 6})


def test_lint_checks_free_functions_and_every_declarator(tmp_path):
    dump = "\n".join([
        "static void ClampValues(int32_t  liCount) {",
        "\t// This is not intended to be complete source code - just some variable hints. Consult a decompiler.",
        "\tint32_t liIndex;",
        "}",
    ]) + "\n"
    (tmp_path / "GameSource").mkdir()
    (tmp_path / "GameSource" / "Free.cpp").write_text(dump, encoding="utf-8")
    code = "\n".join([
        "static void ClampValues(int liCount)",
        "{",
        "    int liIndex = 0, liExtra = 1;",
        "}",
    ]) + "\n"
    viols = lint.lint_file_diff("src/GameSource/Free.cpp", code, {3}, profile="standard", dwarf_root=tmp_path)
    undeclared = {v.message.split("`")[1] for v in viols if v.rule == "dwarf_undeclared_local"}
    assert undeclared == {"liExtra"}


def test_more_declarators_ignores_commas_inside_initializers():
    assert lint._more_declarators(" = Foo(a, b), lpNext = 0, laItems[4];") == ["lpNext", "laItems"]
    assert lint._more_declarators("(a, b);") == []


def test_worker_edit_radius_counts_new_untracked_files(tmp_path):
    repo = _repo(tmp_path)
    (repo / "a.cpp").write_text("int a;\n", encoding="utf-8")
    _git(repo, "add", "a.cpp")
    _git(repo, "commit", "-q", "-m", "base")
    (repo / "a.cpp").write_text("int a = 1;\n", encoding="utf-8")
    (repo / "Helper.h").write_text("int helper();\n", encoding="utf-8")
    assert set(worker._dirty_tracked_files(repo)) == {"a.cpp", "Helper.h"}


def test_function_finder_is_linear_on_long_blank_runs():
    # A call followed by a masked comment block: the old pattern backtracked quadratically there
    # (8 KB of blanks took 0.4 s, so this text would take minutes). The pre-commit hook lints
    # every lane commit, so a slow file stalls the whole campaign.
    import time
    text = "void f()\n{\n    Call(a)" + (" " * 79 + "\n") * 2500 + "    x;\n}\n"
    start = time.perf_counter()
    found = lint._find_enclosing_functions(lint.mask_code(text))
    assert [name for name, *_ in found] == ["f"]
    assert time.perf_counter() - start < 5.0


def test_dwarf_call_tail_ends_on_unbalanced_operator_names():
    # `operator<` / `operator<<` leave a `<` that no template pass removes: the strip used to loop
    # forever on them, hanging the pre-commit hook.
    assert lint._dwarf_call_tail("CgsDev::StrStreamBase::operator<<") is None
    assert lint._dwarf_call_tail("rw::math::vpu::operator<") is None
    assert lint._dwarf_call_tail("CgsContainers::FifoQueue<Foo<int>,32>::Push") == "Push"
    assert lint._dwarf_call_tail("Foo::Foo") is None


def test_lint_coverage_tells_skipped_and_unverifiable_from_checked(tmp_path):
    code = "\n".join([
        "// 0x82001DA0",
        "float a = 0.25f;",
        "// 0x82001DA4",
        "float b = 0.75f;",
        "// 0x82001DA8 (unreadable)",
        "float c = 0.125f;",
    ]) + "\n"
    no_dwarf = tmp_path / "no-dwarf"
    evidence = _FakeEvidence(floats={0x82001DA0: 0.25, 0x82001DA4: 0.5, 0x82001DA8: None})
    seen = lint.Coverage()
    lint.lint_file_diff("src/Foo.cpp", code, {2, 4, 6}, evidence=evidence, coverage=seen, dwarf_root=no_dwarf)
    assert seen.to_dict() == {"float_citation": {"checked": 2, "unverifiable": 1}}
    # Without the image (CI) the same citations are skipped, and the summary says so.
    blind = lint.Coverage()
    lint.lint_file_diff("src/Foo.cpp", code, {2, 4, 6}, coverage=blind, dwarf_root=no_dwarf)
    assert blind.to_dict() == {"float_citation": {"skipped": 3}}
    assert "float citations 3 skipped (no ARTIST image)" in blind.summary()
    assert lint.Coverage().summary().endswith("no evidence-backed check applied")


def test_lint_coverage_counts_functions_dwarf_could_not_check(tmp_path):
    code = "void Foo::Bar()\n{\n    int liCount = 0;\n}\n"
    skipped = lint.Coverage()
    lint.lint_file_diff("src/Foo.cpp", code, {3}, coverage=skipped, dwarf_root=tmp_path / "no-dwarf")
    assert skipped.to_dict() == {"dwarf_function": {"skipped": 1}}
    assert "DWARF functions 1 skipped (no DWARF dumps)" in skipped.summary()
    (tmp_path / "dumps").mkdir()
    unlisted = lint.Coverage()
    lint.lint_file_diff("src/Foo.cpp", code, {3}, coverage=unlisted, dwarf_root=tmp_path / "dumps")
    assert unlisted.to_dict() == {"dwarf_function": {"unverifiable": 1}}


def test_try_counts_a_unity_that_fails_or_never_compiled():
    def measure(obj, artist):
        return [{"artist": "82000000", "name": "A::f", "status": "exact", "size": 8}]
    target = {"passed": True, "object": "a.obj"}
    broken = {"src/A.cpp": target, "src/Unity.cpp": {"passed": False, "errors": ["error C2065"]}}
    chk = worker._check_compiled(broken, ["src/A.cpp", "src/Unity.cpp"], {}, None, False,
                                 measure=measure, categories={})
    assert not chk.passed
    assert chk.compile_failures == [{"source": "src/Unity.cpp", "errors": ["error C2065"]}]
    # A unity the attempt never compiled is a failure too, never a silent pass.
    chk = worker._check_compiled({"src/A.cpp": target}, ["src/A.cpp", "src/Unity.cpp"], {}, None, False,
                                 measure=measure, categories={})
    assert chk.compile_failures == [{"source": "src/Unity.cpp", "errors": ["not compiled"]}]
    assert worker._check_compiled({"src/A.cpp": target}, ["src/A.cpp"], {}, None, False,
                                  measure=measure, categories={}).passed


OVERLOAD_DWARF = """
uint32_t BrnParticle::ParticleModule::StartLionEffect(const uint32_t  luHashedName, const char *const  lpNameForDebug, const uint32_t  luWorldIndex) {
\t// This is not intended to be complete source code - just some variable hints. Consult a decompiler.
\tint32_t liCount;
}

uint32_t BrnParticle::ParticleModule::StartLionEffect(const char *const  lpName, const uint32_t  luWorldIndex) {
\t// This is not intended to be complete source code - just some variable hints. Consult a decompiler.
\tuint32_t uHashedName;
}

void BrnParticle::ParticleEffectHelper::StartEffect(int32_t  liId) {
\t// This is not intended to be complete source code - just some variable hints. Consult a decompiler.
\tBrnParticle::ParticleModule::StartLionEffect(/* parameters */);
}

void BrnParticle::Jump::OnChangeState(int32_t  liState) {
\t// This is not intended to be complete source code - just some variable hints. Consult a decompiler.
\tBrnParticle::ParticleModule::StartLionEffect(/* parameters */);
}
"""


def _overload_dump(tmp_path):
    (tmp_path / "GameSource").mkdir(exist_ok=True)
    (tmp_path / "GameSource" / "ParticleModule.cpp").write_text(OVERLOAD_DWARF, encoding="utf-8")


def test_lint_checks_locals_against_the_matching_overload_only(tmp_path):
    # world r26: the 2-argument overload's DWARF local is uHashedName. Naming ours after the
    # 3-argument overload's parameter (luHashedName) used to pass, because every overload's names
    # were unioned.
    _overload_dump(tmp_path)

    def undeclared(local):
        code = "\n".join([
            "u32 ParticleModule::StartLionEffect(const char* lpcEffectName, u32 luWorldIndex)",
            "{",
            f"    const u32 {local} = HashString(lpcEffectName);",
            f"    return StartLionEffect({local}, lpcEffectName, luWorldIndex);",
            "}",
        ]) + "\n"
        viols = lint.lint_file_diff("src/GameSource/ParticleModule.cpp", code, {3}, dwarf_root=tmp_path)
        return {v.message.split("`")[1] for v in viols if v.rule == "dwarf_undeclared_local"}

    assert undeclared("luHashedName") == {"luHashedName"}
    assert undeclared("uHashedName") == set()


def test_an_overload_dwarf_does_not_list_is_unverifiable_not_checked(tmp_path):
    _overload_dump(tmp_path)
    code = "\n".join([
        "u32 ParticleModule::StartLionEffect(u32 a, u32 b, u32 c, u32 d)",
        "{",
        "    u32 liInvented = a;",
        "}",
    ]) + "\n"
    coverage = lint.Coverage()
    viols = lint.lint_file_diff("src/GameSource/ParticleModule.cpp", code, {3}, dwarf_root=tmp_path,
                                coverage=coverage)
    assert not [v for v in viols if v.rule == "dwarf_undeclared_local"]
    assert coverage.to_dict() == {"dwarf_function": {"unverifiable": 1}}


def test_select_overloads_prefers_matching_parameter_types():
    entries = [
        dwarf.DwarfFunction("F", "F(float)", "x", params=[("float", "lfA")]),
        dwarf.DwarfFunction("F", "F(int32_t)", "x", params=[("const int32_t", "liA")]),
        dwarf.DwarfFunction("F", "F()", "x", params=[]),
    ]
    assert [e.signature for e in lint.select_overloads(entries, "s32 liValue")] == ["F(int32_t)"]
    assert [e.signature for e in lint.select_overloads(entries, "void")] == ["F()"]
    assert lint.select_overloads(entries, "u32 a, u32 b") == []


def test_a_call_moved_into_a_helper_is_not_a_dropped_call(tmp_path):
    # world r27: the hand expansion became a call to ParticleEffectHelper::StartEffect, whose own
    # DWARF entry calls StartLionEffect. That is R1's fix, not a dropped call.
    _overload_dump(tmp_path)
    code = "\n".join([
        "void Jump::OnChangeState(s32 liState)",
        "{",
        "    mEffect.StartEffect(liState);",
        "}",
    ]) + "\n"
    removed = "    mpModule->StartLionEffect(\"jump\", 0);"
    viols = lint.lint_file_diff("src/GameSource/ParticleModule.cpp", code, {3}, removed_lines=[removed],
                                removed_at=[(3, removed)], dwarf_root=tmp_path)
    assert not [v for v in viols if v.rule == "dwarf_call_dropped"]
    # Without the helper call, the same removal is still a dropped call.
    bare = code.replace("    mEffect.StartEffect(liState);", "    miState = liState;")
    viols = lint.lint_file_diff("src/GameSource/ParticleModule.cpp", bare, {3}, removed_lines=[removed],
                                removed_at=[(3, removed)], dwarf_root=tmp_path)
    assert [v.rule for v in viols if v.rule == "dwarf_call_dropped"] == ["dwarf_call_dropped"]


def test_lint_flags_a_member_cpp_a_second_unit_already_compiles(tmp_path):
    # Records 124 and 125: GameTalk, EffectsArbitrator and BaseCollisionGenerator were each
    # compiled by two units, and the XEX link failed on duplicate symbols.
    repo = _repo(tmp_path)
    (repo / "src" / "Gui").mkdir(parents=True)
    (repo / "src" / "SceneManager" / "Collision" / "ContactGenerator").mkdir(parents=True)
    (repo / "src" / "SceneManager" / "Collision" / "ContactGenerator" / "Gen.cpp").write_text("int g;\n", encoding="utf-8")
    (repo / "src" / "Gui" / "GuiUnity.cpp").write_text(
        '#include "../SceneManager/Collision/ContactGenerator/Gen.cpp"\n', encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    unity = repo / "src" / "SceneManager" / "Collision" / "CollisionUnity.cpp"
    unity.write_text('#include "ContactGenerator/Gen.cpp"\n', encoding="utf-8")
    _git(repo, "add", "-A")
    viols = lint.lint_git_diff(repo, staged=True, dwarf_root=tmp_path / "no-dwarf", evidence=_FakeEvidence())
    twice = [v for v in viols if v.rule == "unity_member_twice"]
    assert len(twice) == 1 and "src/Gui/GuiUnity.cpp:1" in twice[0].message
    # Moving the member instead (dropping the other include in the same change) is fine.
    (repo / "src" / "Gui" / "GuiUnity.cpp").write_text("\n", encoding="utf-8")
    _git(repo, "add", "-A")
    viols = lint.lint_git_diff(repo, staged=True, dwarf_root=tmp_path / "no-dwarf", evidence=_FakeEvidence())
    assert not [v for v in viols if v.rule == "unity_member_twice"]


def test_a_neighbour_lines_citation_is_not_a_literals_own():
    # world r28 (BrnCoronaManager.cpp:35/36): the second constant borrowed the first line's
    # trailing citation, which holds 48400.0, and read as a mismatch.
    code = "\n".join([
        "static f32 kfCoronaFadeDistance = 48400.0f; // 0x82F242CC, squared distance.",
        "static const f32 kfNoFadeDistanceSqrd = 62500.0f;",
    ]) + "\n"
    evidence = _FakeEvidence(floats={0x82F242CC: 48400.0})
    rules = {v.line: v.rule for v in lint.lint_file_diff("src/Foo.cpp", code, {1, 2}, evidence=evidence)}
    assert 1 not in rules
    assert rules.get(2) == "uncited_float_constant"


# --------------------------------------------------------------------------- dossier.py batch
def test_a_batch_dossier_compiles_and_loads_the_image_once(monkeypatch, tmp_path):
    import bytematch

    made, compiles, calls = [], [], []

    class FakeArtist:
        def __init__(self):
            made.append(self)

        def preload(self):
            return self

    def fake_compile(tree, xdk, sources, jobs=8, batch=150):
        compiles.append((list(sources), bytematch.CACHE))
        return {sources[0]: {"passed": True, "object": "unit.obj"}}

    def fake_build(name, tree, **kw):
        calls.append((name, kw))
        return {"name": name}

    monkeypatch.setattr(dossier.artist_mod, "Artist", FakeArtist)
    monkeypatch.setattr(bytematch, "compile_sources", fake_compile)
    monkeypatch.setattr(bytematch, "CACHE", bytematch.CACHE)
    monkeypatch.setattr(dossier, "build_dossier", fake_build)

    out = list(dossier.build_dossiers(["A", "B", "C"], tmp_path, source="src/U.cpp", compile_first=True,
                                      xdk=tmp_path, cache=tmp_path / "private"))
    assert out[0] == (None, {"passed": True, "object": "unit.obj"})
    assert [n for n, _ in out[1:]] == ["A", "B", "C"]
    assert len(made) == 1 and len(compiles) == 1
    assert compiles[0] == (["src/U.cpp"], (tmp_path / "private").resolve())
    # Every dossier shares the one image, index and object cache.
    assert all(kw["artist"] is made[0] for _, kw in calls)
    assert len({id(kw["index"]) for _, kw in calls}) == 1
    assert len({id(kw["objects"]) for _, kw in calls}) == 1


def test_a_batch_dossier_refuses_a_failed_compile(monkeypatch, tmp_path):
    import bytematch

    monkeypatch.setattr(dossier.artist_mod, "Artist", lambda: type("A", (), {"preload": lambda s: s})())
    monkeypatch.setattr(bytematch, "compile_sources",
                        lambda *a, **k: {"src/U.cpp": {"passed": False, "errors": "C2065"}})
    with pytest.raises(SystemExit, match="C2065"):
        next(dossier.build_dossiers(["A"], tmp_path, source="src/U.cpp", compile_first=True, xdk=tmp_path))
