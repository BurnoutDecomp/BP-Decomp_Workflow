from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent))
from build_tu_index import build_index

GCM = "C:/WINDOWS/TEMP/DBSWORK/a/C:/usr/local/cell//target/ppu/include/cell/gcm/gcm_implementation_sub.h"
ALTIVEC = "C:/WINDOWS/TEMP/DBSWORK/a/c:/usr/local/cell/host-win32/ppu/bin/../lib/gcc/ppu-lv2/4.0.2/include/altivec.h"
INTRINSICS = "C:/WINDOWS/TEMP/DBSWORK/a/C:/usr/local/cell//target/ppu/include/ppu_intrinsics_gcc.h"
BLOOM = "GameSource/Unity/../Graphics/PostFx/BrnPostFxBloom.cpp"


def entry(primary_file, addr, ps3=None):
    return {"primary_file": primary_file, "x360_addrs": [addr], "decfigs_ps3_addr": ps3}


def test_toolchain_primary_files_join_the_tu_of_the_file_that_defines_them():
    # DecFIGS keyed these on an inlined Cell SDK header (the file of their first line entry).
    identity = {
        "BrnPostFxBloom::Render": entry(BLOOM, "0x82401000"),
        "BrnPostFxBloom::PrepareDownSampleBuffer": entry(GCM, "0x82401AE8", "1"),
        "BrnNetwork::NetworkRounder::RoundFloatToAccuracy": entry(INTRINSICS, "0x8258B090", "2"),
        "BrnTrigger::BoxRegion::ComputeDirection": entry(ALTIVEC, "0x821F2CA8", "3"),
        "BrnGui::Plain::Method": {"primary_file": None, "x360_addrs": ["0x82000000"]},
    }
    decfigs = {
        "1": {"home_file": "SDKs/EATech/include/ps3/gcm/renderengine/device.h", "inlined_files": [GCM, BLOOM]},
        "2": {"home_file": "GameSource/Network/Utilities/BrnNetworkRounder.cpp", "inlined_files": [INTRINSICS]},
        "3": {"home_file": "SharedClasses/Trigger/BrnRegion.h", "inlined_files": [ALTIVEC]},
    }
    native = {0x821F2CA8: ["src/SharedClasses/Trigger/BrnRegion.cpp", "src/SharedClasses/SharedUnity.cpp"]}
    index = build_index(identity, {}, decfigs=decfigs, native=native)

    assert not [key for key in index if "DBSWORK" in key]
    # the existing TU's spelling, so the function joins its siblings
    assert index[BLOOM]["functions"] == ["BrnPostFxBloom::PrepareDownSampleBuffer", "BrnPostFxBloom::Render"]
    assert index[BLOOM]["n_decfigs"] == 2 and index[BLOOM]["source"] == "decfigs"
    assert index["GameSource/Network/Utilities/BrnNetworkRounder.cpp"]["functions"] == \
        ["BrnNetwork::NetworkRounder::RoundFloatToAccuracy"]
    # DecFIGS names only a header: the native source that defines it decides
    assert index["SharedClasses/Trigger/BrnRegion.cpp"]["functions"] == ["BrnTrigger::BoxRegion::ComputeDirection"]
    assert index["class:BrnGui::Plain"]["functions"] == ["BrnGui::Plain::Method"]


def test_a_toolchain_primary_file_with_no_evidence_falls_back_to_its_class():
    identity = {"BrnAI::Thing::Angle": entry(ALTIVEC, "0x82766B20", "9")}
    index = build_index(identity, {}, decfigs={}, native={})
    assert list(index) == ["class:BrnAI::Thing"]
    assert index["class:BrnAI::Thing"]["source"] == "class" and index["class:BrnAI::Thing"]["n_decfigs"] == 0
