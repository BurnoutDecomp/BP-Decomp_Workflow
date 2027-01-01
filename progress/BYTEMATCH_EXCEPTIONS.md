# Exceptions and workarounds in the byte-matched source

A function counts as matched when our C++ compiles to ARTIST's exact bytes. That does not prove that every line of it is
the original's. This list names every place on the `x360` branch where we know that the source goes beyond the evidence,
depends on a special setting, or is exact only under a condition. Last full review: 2027-01-01.

| Group | How much | What it means |
|---|---|---|
| [1. Exceptions the maintainer allowed](#1-exceptions-the-maintainer-allowed) | 142 functions, 207,516 bytes | Everything is proven but one named detail, which is ours |
| [2. Older workarounds that are still needed](#2-older-workarounds-that-are-still-needed) | 11 functions, 4,520 bytes | Written to fit the bytes before the rules were strict |
| [3. Exact only outside their unit](#3-exact-only-outside-their-unit) | 20 functions, 4,500 bytes | The file matches when compiled alone, not inside its unit |
| [4. Compiler versions and settings](#4-compiler-versions-and-settings) | 2 older compilers, 27 entries for folders | How single libraries were built |
| [5. Assembly, jumps and forced inlining](#5-assembly-jumps-and-forced-inlining) | see there | Constructs that need a reason |
| [6. Names and locals that are ours](#6-names-and-locals-that-are-ours) | 2,564 functions | No trace in the bytes, so nothing but the debug data can show them |
| [7. What an exact verdict does not check](#7-what-an-exact-verdict-does-not-check) | all | The limits of the comparison |

Groups 1 and 2 hold functions whose source we would change if a build showed the original. A new entry in group 1 needs the
maintainer's yes, each time.

## 1. Exceptions the maintainer allowed

ARTIST's constant blocks hold eight constants of shared headers that no function in the image reads. The
Xbox 360 compiler keeps such a word when any function it parses names the constant, even one that is never
called, so each constant had a reader in the original source. No build shows which.

On 2026-12-28 the maintainer allowed eight labelled placeholders on the `x360` branch, for these constants
and no others: inline functions named `PlaceholderReader_*`, never called and never emitted, whose comments
say that they are not original code. Without them the functions below read their constants at the wrong
distance. Their own code is ARTIST's either way.

On 2026-12-29 the maintainer allowed one more, for the physics unit only: `KF_JOINT_ANGLE_BREAK_EXTENT` also has a
placeholder that is compiled (`PlaceholderReader_KF_JOINT_ANGLE_BREAK_EXTENT_Compiled` in `BrnPhysicsUnity2.cpp`).
ARTIST's functions there read every 0.8 through that constant, which the compiler does only after a compiled
function has read it. The linker drops the placeholder, as it dropped the original: it is not in the linked image.
The four functions that need it are marked "compiled" below.

| Constant | Value | Header |
|---|---|---|
| `ICE::MILE` | 1.609 | `src/SDKs/Packages/ICE/ICEMath.hpp` |
| `KF_VECTOR_NORMALISED_TOLERANCE` | 0.01 | `BrnVerletConstants.h` |
| `KF_JOINT_ANGLE_BREAK_EXTENT` | 0.8 | `BrnArticulatedJointPool.h` |
| `KF_SHOWTIME_UNCAP_SPEED_LIMIT_TIME` | 0.3 | `BrnVehicleManager.h` |
| `KF_EVENT_START_RESET_DEFER_TIME` | 0.15 | `BrnActiveRaceCar.h` |
| `KF_OUT_OF_RANGE_TO_LOSE_TIME` | 20.0 | `BrnPursuitModeScoring.h` |
| `KAI_RESULT_TYPE_MEMORY_SIZE` | {80, 112, 0} | `CgsCollisionResult.h` |
| `MIN_FLOAT` | 1.17549435e-38 | `CgsAxisAlignedBox.h` |

112 functions, 168,976 bytes, matched on 2026-12-29:

| Address | Bytes | Function |
|---|---|---|
| `0x82234A00` | 1392 | `BrnDirector::ArbStateRoaming::ProcessPossibleFX` |
| `0x822817D8` | 568 | `BrnParticle::ParticleModule::Update` |
| `0x822A4F50` | 668 | `BrnWorld::ActiveRaceCar::UpdateEngineState` |
| `0x822A7140` | 864 | `BrnWorld::PowerParkingManager::UpdateScoring` |
| `0x822A9D38` | 176 | `BrnWorld::PropEntityInstance::CalculateEaseInSpeedModulation` |
| `0x822BDAB0` | 1388 | `BrnWorld::RaceCarEntityModule::DebugRenderPosition` |
| `0x822C1128` | 1196 | `BrnWorld::BoostBurnout2::ApplyUpdate` |
| `0x822C2538` | 2884 | `BrnWorld::RaceCarEntityModuleDebugComponent::OnActivate` |
| `0x822CE9E0` | 1220 | `BrnWorld::RaceCarEntityModule::CheckForResetOnTrackConditions` |
| `0x822D1600` | 1484 | `BrnWorld::RaceCarEntityModule::SubmitCoronasForRaceCar` |
| `0x822D2280` | 640 | `BrnWorld::RaceCarEntityModule::UpdateRaceCarCollisionTagging` |
| `0x822DE3F8` | 2900 | `BrnWorld::PropEntityDebugComponent::RenderModuleStats` |
| `0x822EFF48` | 1568 | `BrnWorld::PropEntityDebugComponent::RenderCellGrid` |
| `0x822F8130` | 716 | `BrnWorld::BoostStrategy::Update` |
| `0x822F8400` | 1204 | `BrnWorld::PowerParkingManager::Update` |
| `0x822F9020` | 428 | `BrnWorld::CrashPlayManager::UpdateTrafficStomp` |
| `0x822FA890` | 1904 | `BrnWorld::PropEntityModule::ProcessContacts` |
| `0x822FD898` | 2904 | `BrnWorld::RaceCarEntityModule::Construct` |
| `0x82300B38` | 2792 | `BrnWorld::RaceCarEntityModule::AddRaceCarToStartingGridOrFreeburnLobby` |
| `0x823020D0` | 712 | `BrnWorld::CrashPlayManager::UpdateMomentum` |
| `0x82304690` | 2268 | `BrnWorld::RaceCarEntityModule::UpdateBoost` |
| `0x8230BE08` | 6940 | `BrnWorld::RaceCarEntityModule::HandleGameActions` |
| `0x823129A0` | 140 | `BrnGameState::CrashModeScoring::HasCrashModeEnded` |
| `0x82320808` | 1284 | `BrnGameState::CrashModeScoring::Update` |
| `0x82331E98` | 1056 | `BrnGameState::StuntAttackMode::Start` |
| `0x8240A778` | 6188 | `BrnRendererModule::Construct` |
| `0x8257A1E8` | 348 | `BrnNetwork::PlayerFinishedRoundMessage::PackOrUnpack` |
| `0x825C6088` | 3952 | `BrnPhysics::Vehicle::VehicleManager::ValidateRaceCarWorldContact` (compiled) |
| `0x825CF718` | 760 | `BrnPhysics::Vehicle::VehiclePhysics::SetupSuspension` |
| `0x825CFD20` | 740 | `BrnPhysics::Vehicle::VehiclePhysics::UpdateFreezing` |
| `0x825D41A8` | 1736 | `BrnPhysics::Vehicle::VehiclePhysics::HandleWheelFrictionCrashing` |
| `0x825D63B8` | 764 | `BrnPhysics::Vehicle::Wheel::TireAttribs::PrepareRearTireForAI` |
| `0x825F3FB8` | 3356 | `BrnPhysics::Vehicle::VehicleAttribs::Construct` (compiled) |
| `0x825F58E0` | 2488 | `BrnPhysics::Vehicle::VehicleAttribs::SetupAttribsForAI` (compiled) |
| `0x825F6338` | 780 | `BrnPhysics::Vehicle::VehiclePhysics::UpdateDownForce` |
| `0x825F6648` | 820 | `BrnPhysics::Vehicle::VehiclePhysics::UpdateWheelInertia` |
| `0x8262EBE8` | 2616 | `BrnPhysics::Vehicle::RaceCarPhysics::UpdateAftertouch` |
| `0x82638148` | 1732 | `BrnPhysics::Vehicle::VehiclePhysics::UpdateDriving` |
| `0x8263B7C8` | 3772 | `BrnPhysics::Vehicle::VehicleManager::Construct` (compiled) |
| `0x82644FA8` | 4152 | `BrnPhysics::Vehicle::VehicleManager::UpdateVehiclePhysics` |
| `0x82687480` | 456 | `BrnSound::Logic::MusicEffect::JumpHpf::Prepare` |
| `0x82687648` | 408 | `BrnSound::Logic::MusicEffect::JumpHpf::Release` |
| `0x826B78A0` | 3408 | `BrnSound::Vehicles::Wheels::WheelControl::UpdateSkidValues` |
| `0x826BB6F0` | 704 | `BrnSound::Logic::MusicStream::UpdateVoiceParams` |
| `0x826CB710` | 2476 | `BrnSound::Vehicles::Engines::PhysicsControl::UpdateParams` |
| `0x827088B8` | 528 | `BrnTraffic::TrafficEntityModule::ResetEventData` |
| `0x82715A18` | 532 | `BrnTraffic::TrafficEntityModule::UpdateCrashSlider` |
| `0x82716F10` | 932 | `BrnTraffic::TrafficEntityModule::CalcRaceCarOnStartGridFuzzyScores` |
| `0x82717C48` | 2436 | `BrnTraffic::TrafficEntityModule::UpdateParams_PrecalcBehaviourParams` |
| `0x82718CD8` | 368 | `BrnTraffic::TrafficEntityModule::CalculateDriverGasBrake` |
| `0x8271F298` | 1916 | `BrnTraffic::TrafficEntityModule::GeneratePotentialLeapedAndStompedCarsOutput` |
| `0x82721B08` | 324 | `BrnTraffic::TrafficEntityModule::CalcTimeToNextGeneration` |
| `0x827247F0` | 520 | `BrnTraffic::TrafficEntityModule::UpdateParams_TryToReinsertParam` |
| `0x827249F8` | 1636 | `BrnTraffic::TrafficEntityModule::DoesParamNeedToStopForStopline` |
| `0x82725880` | 1080 | `BrnTraffic::TrafficEntityModule::UpdateParams_HandleLaneChanges` |
| `0x82726470` | 428 | `BrnTraffic::TrafficEntityModule::IsParamTooClose` |
| `0x82726CD0` | 2708 | `BrnTraffic::TrafficEntityModule::ProcessNearbyTrafficSceneQueryResults` |
| `0x82727BB0` | 2128 | `BrnTraffic::TrafficEntityModule::SubmitCoronasForVehicle` |
| `0x8272BC68` | 936 | `BrnTraffic::TrafficEntityModule::Pressure_PickSplitToTake` |
| `0x8272C010` | 564 | `BrnTraffic::TrafficEntityModule::CheckIfPhysicalVehicleIsStuck` |
| `0x8272CDA0` | 3296 | `BrnTraffic::TrafficEntityModule::Reset` |
| `0x82738468` | 2072 | `BrnTraffic::TrafficEntityModule::UpdateParam_CheckIfNeedToSlow` |
| `0x82738C80` | 2528 | `BrnTraffic::TrafficEntityModule::UpdateParams_IncrementParam` |
| `0x8273D378` | 2388 | `BrnTraffic::TrafficEntityModule::UpdateSympatheticCrashing` |
| `0x8273DFC0` | 1972 | `BrnTraffic::TrafficEntityModule::DriveTowardsTarget` |
| `0x8273EB60` | 932 | `BrnTraffic::TrafficEntityModule::UpdateGiveUpManoeuvre` |
| `0x82740220` | 5472 | `BrnTraffic::TrafficEntityModule::Construct` |
| `0x82742CE8` | 232 | `BrnTraffic::TrafficEntityModule::HandleResetRaceCarEvents` |
| `0x82743038` | 1476 | `BrnTraffic::TrafficEntityModule::SpawnShowtimeTraffic` |
| `0x82743600` | 1404 | `BrnTraffic::TrafficEntityModule::FillNewHull` |
| `0x82745218` | 5460 | `BrnTraffic::TrafficEntityModule::UpdateJunctionFUP` |
| `0x82747488` | 140 | `BrnTraffic::TrafficEntityModule::KillTrafficOnStartGridWholeSale` |
| `0x82747998` | 544 | `BrnTraffic::TrafficEntityModule::AIPostSceneQueryRequests` |
| `0x827480D8` | 1900 | `BrnTraffic::TrafficEntityModule::HandlePrepareForModeAction` |
| `0x82748A40` | 1076 | `BrnTraffic::TrafficEntityModule::SpawnNewTraffic` |
| `0x82748E78` | 5768 | `BrnTraffic::TrafficEntityModule::GenerateDriverInputs` |
| `0x8274B660` | 2888 | `BrnTraffic::TrafficEntityModule::HandleExternalRequests` |
| `0x82755058` | 844 | `BrnTraffic::DebugComponent::DrawVehicleSwervingDebugging` |
| `0x82756D48` | 852 | `BrnTraffic::Vehicle::UpdateEffects` |
| `0x82759D68` | 912 | `BrnTraffic::DebugComponent::DrawParamBehaviours` |
| `0x8275A0F8` | 664 | `BrnTraffic::DebugComponent::DrawParamSlowData` |
| `0x8275BE28` | 1132 | `BrnTraffic::DebugComponent::DrawAvoidance` |
| `0x82762530` | 4472 | `BrnTraffic::DebugComponent::OnActivate` |
| `0x82766150` | 544 | `BrnAI::AIDriver::ChooseAggressiveSteeringFan` |
| `0x82766C40` | 444 | `BrnAI::BuzzBy::MaintainAheadOrBehind` |
| `0x8276F610` | 652 | `BrnAI::AICar::CalcPersonalitySpeed` |
| `0x827747F8` | 548 | `BrnAI::RaceBalancingDebugComponent::DrawGraphFrame` |
| `0x82778598` | 1432 | `BrnAI::ResetOnTrackDebugComponent::RenderHUD` |
| `0x8277BD20` | 684 | `BrnAI::AICar::OnModeStart` |
| `0x8277DFC8` | 140 | `BrnAI::AIAggression::CanSlam` |
| `0x82780288` | 652 | `BrnAI::RouteMapDebugComponent::DrawAISectionInfo` |
| `0x82780B18` | 2780 | `BrnAI::RacingLineGenerator::GetPointAndNormalOnCurve` |
| `0x82783740` | 868 | `BrnAI::HardNoGoMap::Render` |
| `0x82786DB8` | 1508 | `BrnAI::SteeringFan::IncludeRouteParallelTracking` |
| `0x827881B0` | 1412 | `BrnAI::SteeringFan::IncludeDriftDirectionTracking` |
| `0x82788738` | 1412 | `BrnAI::SteeringFan::IncludeDriftLocationTracking` |
| `0x8278BBE0` | 1580 | `BrnAI::AIDebugComponent::DrawChevrons` |
| `0x8278DD28` | 1092 | `BrnAI::RouteMapDebugComponent::DrawEventBlockSectionsInMap` |
| `0x8278E930` | 724 | `BrnAI::RacingLineGenerator::GetCentreCentreLineHere` |
| `0x827916E0` | 320 | `BrnAI::RaceBalancingManager::ComputeTargetSpeed` |
| `0x827940A0` | 320 | `BrnAI::RouteMapDebugComponent::RenderHUD` |
| `0x827D6060` | 904 | `BrnWorld::EnvironmentSettings::EnvironmentManager::Update` |
| `0x828BB1E8` | 692 | `CgsSceneManager::LooseOctree::PrepareRecursive` |
| `0x828BFE80` | 2904 | `CgsSceneManager::TriangleCollisionDebugComponent::TestPolySoupBoxCollision` |
| `0x82C4B940` | 72 | `BrnPhysics::Deformation::`dynamic initializer for 'KVF_CAR_BBOX_SHRINK''` |
| `0x82C4BD40` | 384 | ``dynamic initializer for 'KAV_GLASS_FRACTURE_UV_OFFSETS''` |
| `0x82C4BFC8` | 144 | `BrnWorld::`dynamic initializer for 'KA_CAR_SELECT_NORMAL_RANDOMISE''` |
| `0x82C61860` | 72 | `BrnTraffic::`dynamic initializer for 'kfVehicle_AvoidRadiusSq_CollideRadiusSq_MaxFloat_W''` |
| `0x82C66318` | 72 | `BrnTraffic::`dynamic initializer for 'kfVehicle_AvoidRadiusSq_CollideRadiusSq_MaxFloat_W''` |
| `0x82C66E08` | 72 | `BrnTraffic::`anonymous namespace'::`dynamic initializer for 'kfManoeuvreStuckReverse_MaxTime_Phase0Dot_Phase1Speed_W''` |
| `0x82C66ED8` | 64 | `BrnTraffic::`anonymous namespace'::`dynamic initializer for 'kfSympCrash_MaxDistFromCameraSq_MaxDistFromCameraShowTimeSq_ZW''` |
| `0x82C679C0` | 72 | `BrnPhysics::Deformation::`dynamic initializer for 'KVF_CAR_BBOX_SHRINK''` |

### Functions compiled without optimisation

ARTIST holds two functions as unoptimised code inside objects that are optimised everywhere else: every local is
stored and read again. Only `#pragma optimize("", off)` around the function gives that. The maintainer allowed it
on 2026-12-29 for these two and no others.

| Address | Bytes | Function |
|---|---|---|
| `0x82B2C5F8` | 76 | `SocketCallback` |
| `0x82B500F8` | 452 | `EA::Allocator::GeneralAllocator::Shutdown` |

### One assert whose wording is not original

`PhotoBoothComponent::SetVisualStyle` had an assert for unknown styles: the PS3's line numbers leave the room for a
fourth arm of its switch, and the order of ARTIST's strings needs a streamed assert there. Every caller passes a
constant, so both builds fold it away and no build keeps its text. The maintainer allowed our own wording on
2026-12-29, for this one only. The source says so.

| Address | Bytes | Function that needs it |
|---|---|---|
| `0x824C1F68` | 1128 | `BrnGui::Intro::HandleIncomingEvents` |

### Asserts on ObjectPool::Prepare

ARTIST keeps the fill of an object pool as a loop where its owner runs `ObjectPool::Prepare`, however small the pool
is, and unrolls it everywhere else. An assert on the result, which is always true and leaves no code, gives exactly
that, and then `Prepare` is `Clear()`, as DWARF's locals say. No build keeps the asserts' texts: ours are the checked
expressions, in the style of ARTIST's `mResultsQueue.Prepare()` (`0x82007FE4`). The maintainer allowed them on
2026-12-30, for these three places only.

| Address | Bytes | Function |
|---|---|---|
| `0x8223DBE0` | 172 | `BrnDirector::Camera::BehaviourManager::Prepare` |
| `0x82338B50` | 64 | `BrnGameState::StuntModeScoringOnline::Prepare` |
| `0x826FAA18` | 160 | `CgsSound::Logic::StateManager::StateManager` |

### Two start values that no build shows

`SatNavRenderer::RenderIconsForSatNav` has two locals that nobody reads. DWARF gives their names and types. ARTIST's
code needs both to have a start value, and no build shows which: ours is zero. The maintainer allowed it on
2026-12-30, for this function only.

| Address | Bytes | Function |
|---|---|---|
| `0x8245F978` | 1972 | `BrnGui::SatNavRenderer::RenderIconsForSatNav` |

### A tenth placeholder, in one traffic unit

ARTIST keeps `KF_VEHICLE_BRAKING_FACTOR` (or one of the two 2.0 behind it) at `0x820C0E00` in the unit of the traffic
debug component, although no function there reads it. `BrnTrafficUnity2.cpp` therefore has one more labelled inline
placeholder, `PlaceholderReader_KF_VEHICLE_BRAKING_FACTOR`, never called and never emitted. The maintainer allowed it on
2027-01-01, for this unit only. (A switch of ours that kept the replay stream's header out of this unit was allowed with it
and is gone: the headers now include what ARTIST's units show.)

| Address | Bytes | Function |
|---|---|---|
| `0x82755F40` | 1520 | `BrnTraffic::Param::Initialise` |
| `0x8275D500` | 1772 | `BrnTraffic::Fuzzy::FuzzyBehaviourLogic::ResetToDefaults` |

Seven functions of the first table stand in the same unit and rely on it as well: `0x82755058`, `0x82756D48`, `0x82759D68`,
`0x8275A0F8`, `0x8275BE28`, `0x82762530` and `0x82C679C0`.

### Three functions with a detail no build shows

In each of these everything but one detail is proven, and the source marks the detail as ours. The maintainer allowed
them on 2027-01-01, for these three functions only.

| Address | Bytes | Function | What is ours |
|---|---|---|---|
| `0x8260FB60` | 3416 | `BrnPhysics::Props::PropManager::HandleContactWithLeanProp` | the values of three locals that DWARF names and nobody reads |
| `0x82301BB0` | 1156 | `BrnWorld::RaceCarEntityModule::UpdateReplayStreaming` | the names of two one-line accessors of the replay serialiser |
| `0x8275AEC0` | 1064 | `BrnTraffic::DebugComponent::DrawStuckDetection` | two statements that leave no code; DWARF and the PS3's line numbers show that something stood there |

### An eleventh placeholder, in the game state unit

From `CarSelectManager::UpdateRequestCarChangeState` on, ARTIST's functions of the game state unit read 0.85 through
`KF_CAR_DEFORMED_AMOUNT` (`0x82029BB8`). The compiler does that only when a function compiled before them reads the
constant, and no build shows which one did. `PlaceholderReader_KF_CAR_DEFORMED_AMOUNT_Compiled` in
`BrnGameStateUnity.cpp` takes its place: it is compiled, never called, and the linker drops it. The maintainer allowed it
on 2027-01-01, for this unit only.

| Address | Bytes | Function |
|---|---|---|
| `0x82387AB8` | 540 | `BrnGameState::CarSelectManager::UpdateRequestCarChangeState` |

### Two constants of a function that no build names

ARTIST's code loads these two values the way it does for a static constant of the function and not for a literal, and DWARF
lists no such constant there. Their names and places are ours, and the source says so. The maintainer allowed them on
2027-01-01, for these two functions only.

| Address | Bytes | Function | The constant |
|---|---|---|---|
| `0x82429C08` | 3112 | `BrnGui::EventInfoComponent::UpdateStuntAttack` | the empty text of the blank fields |
| `0x8275B678` | 1224 | `BrnTraffic::DebugComponent::DrawKillZone` | 2.0, added to the divisor of the centre |

### Two more placeholders, for two tables

Both constants are in DWARF and in ARTIST's image, and no build shows which function named them. The maintainer allowed
both placeholders on 2027-01-01, each for its unit only; they are the twelfth and the thirteenth.

- ARTIST keeps `kfTwoThirds` at `0x8203DBFC`, but the corona table loads its 2/3 from another word, `0x8200AECC`.
  `PlaceholderReader_kfTwoThirds` in `BrnCoronaManager.cpp` is inline, never called and never emitted. The table writes the
  number out.
- ARTIST's start-up code of the effects unit reads 80.0 through `kfNumParticlePerSecond` (`0x8200DD00`).
  `PlaceholderReader_kfNumParticlePerSecond_Compiled` in `EffectsModule.cpp` is compiled, never called, and the linker drops it.

| Address | Bytes | Function |
|---|---|---|
| `0x82C4EDD8` | 1596 | start-up code of `BrnCoronaManager::s_atlasUVs` |
| `0x82C4A260` | 312 | start-up code of `BrnEffects::gSparkShowerControllerShowtimeBounce` |

### Start values that nothing reads

DWARF names these locals. Nothing reads the value they start with, and no build shows that they had one, but ARTIST's
order of operands and reloads needs it. The maintainer allowed them on 2027-01-01, for these places only.

| Address | Bytes | Function | What is ours |
|---|---|---|---|
| `0x82800798` | 4608 | `CgsGraphics::TextRenderer::RenderStringFadingY` | `lpFontChar` starts as `NULL` |
| `0x827FF670` | 4388 | `CgsGraphics::TextRenderer::RenderStringInternal` | `lpFontChar` starts as `NULL` |
| `0x8234E8C8` | 1736 | `BrnGameState::StreetManager::FindUpcomingStreetsByRecursiveWalking` | `liCornerIndex` starts as 0 |
| `0x827F9510` | 612 | `CgsGraphics::Camera::LookAt` | only the names of its locals; its form changes a header that `0x8234E8C8` shares, which then needs the 0 above |
| `0x82816EC0` | 344 | `CgsDev::Debug3DImmediateRender::BuildSphereIndices` | `liIndex2` starts as 0 |

### Three more functions with a detail no build shows

The maintainer allowed them on 2027-01-01, for these three functions only.

| Address | Bytes | Function | What is ours |
|---|---|---|---|
| `0x82B46248` | 844 | `NFSLiveLink::UpdateChannelMonitoring` | a local, `lpParams`, that nobody reads |
| `0x8288C960` | 708 | `CgsNetwork::BuddyManagerX360::Update` | the name and the place of a small function, `HasSession`; ARTIST's code shows what it does |
| `0x82B4C2A8` | 668 | `NFSMixMap::UpdateEvtMixCtls` | a statement that leaves no code; the length of ARTIST's jump table shows that something stood there |

### Five functions behind three details no build shows

The maintainer allowed them on 2027-01-01 (evening), for these places only.

| Address | Bytes | Function | What is ours |
|---|---|---|---|
| `0x82468170` | 3248 | `BrnGui::InGameMessageRenderer::RecvEvent` | the first loop of `BitArray::ORArrays` (see below) |
| `0x82220BC0` | 680 | `BrnDirector::Camera::CameraState::Interpolate` | the first loop of `BitArray::ANDArrays` |
| `0x8242C338` | 108 | `BrnGui::AchievementPopupComponent::DisplayNewAchievementNotification` | the first loop of `BitArray::ORArrays` |
| `0x828228D0` | 756 | `CgsDev::DebugUI::DebugUI::DockWindow` | an empty block under `default:`, which runs on into the top edge; the PS3 has four lines there that left no code |
| `0x82363A88` | 104 | `BrnGameState::MugshotManager::Construct` | the condition and the wording of an assert that always holds; DWARF has a block there that left no code |

`ORArrays` and `ANDArrays` combine two sets of flags field by field. Both builds only combine sets of one field, so a
loop over sixteen fields at a time would never run and would leave no code. Two things point to one: in both helpers
the PS3's line table has 24 lines between the loop's variable and the only statement, which is exactly the room such a
loop takes; and ARTIST loads the second set first, which our compiler does only when a loop that never runs stands in
front. What the loop holds is our reading.

### Values that nothing reads

ARTIST's data holds single values that no function reads and that neither DWARF nor the PS3 build names. They are
real bytes of the image, found by comparing the layout of our data with ARTIST's; without them a function addresses
what stands behind at the wrong distance. The source defines them with ARTIST's value under a provisional name that
carries the address. No code was added for them.

| Address | Value | Source | Function that needs it | Bytes |
|---|---|---|---|---|
| `0x82FAE288`, `0x82FAE289` | two zero bytes | `BrnGameModule.cpp` | `0x823C9EA8` `BrnGame::BrnGameModule::Construct` | 5116 |
| `0x8207A94C` | 0.00001 | `ICECamera.cpp` | `0x82534950` `ICE::ICEWidgetMenu::Render` | 2444 |
| `0x8202ABFC` | 5.0 | `BrnMugshotManager.cpp` | `0x82365B20` `BrnGameState::TrainingManager::RequestTraining` | 1192 |
| `0x8204BD08` | 1.0 | `BrnEventInfo.cpp` | `0x824356C8` `BrnGui::RoadRuleComponent::Update` | 524 |
| `0x8214AF1C`, `0x8214AF24` | "Master", "Basic Master" | `CreateBasicMasterVoice.cpp` | `0x82B6F048` `rw::audio::core::FastFirEngine::Configure` | 732 |
| `0x82180F50` | the 64-bit FNV basis | `RwHash32String.cpp` | `0x82BBD228` `InitOSGlobalSystem` | 340 |
| `0x820C4874` | 4.5 | `BrnAISteeringFan.cpp` | `0x82787E58` `BrnAI::SteeringFan::IncludeDriveCloseToPlayer` | 856 |

The same function needs the name list of the event information component in ARTIST's order. One of its entries,
`0x8204BC10` ("TakedownNumbersAnimator"), is read by the code but named by no build:
`KAC_TAKEDOWN_NUMBERS_ANIMATOR_NAME` is ours, in the style of its neighbours.

Six older ones of the same kind stand in the sound and physics units (`KF_UNREAD_820AA45C`, `KAF_UNREAD_820AA4CC`,
`KF_UNREAD_820AA514`, `KF_UNREAD_820AA518`, `KF_UNREAD_820AA544`, `KF_UNREAD_82FB8380`).

## 2. Older workarounds that are still needed

These are older than today's rules. The source marks them `FAKEMATCH`. On 2027-01-01 all 21 such marks were tested against
plain forms. Eleven workarounds were not needed and are gone: where a local of ours or a `volatile` stood, a local that
DWARF lists gives the same bytes, and two constructors that were kept out of line by force stand in their source file, as
DWARF says. Three marks stood at ordinary comparisons and sums written in ARTIST's order; they only lost the mark. Seven
remain:

| Address | Bytes | Where | What is not proven |
|---|---|---|---|
| `0x82802DB8`<br>`0x82802E60`<br>`0x82803560`<br>`0x8280A248`<br>`0x8280DFB0` | 816 | `attribhashmap.h`, `AddRef` | `__forceinline`: as a plain inline function the unit of the attribute system calls it, and ARTIST expands it. |
| `0x82B07D58` | 92 | `Apt.cpp`, `AptCallFunctionInternal` | External linkage for a function that looks file-local. With `static` our compiler expands it into its only caller; ARTIST calls it. |
| `0x82435040` | 92 | `BrnChallengeListComponent.cpp`, `GetHighlightedChallengeID` | A local for the found entry that DWARF does not list. Without it the lookup runs twice; ARTIST runs it once. |
| `0x822E85F0` | 452 | `BrnRaceCarEntityModule.cpp`, `UpdateCrashingPlayerContacts` | Three locals for the two ids and the owner that DWARF does not list. ARTIST keeps all three in registers across a call. |
| `0x8248FF50` | 1608 | `BrnOnlineGameRoomPlayerInfo.cpp`, `CheckForComponents` | A `char*` local for a component name that DWARF does not list. ARTIST measures the length of the name at run time. |
| `0x822CD650` | 176 | `BrnReplayPropEntitySerialiser.h`, `CheckPreviousFrameCleared` | A reference to the live frame. The class exists on the Xbox 360 only, so no build lists its locals. |
| `0x82320808` | 1284 | `BrnCrashModeScoring.cpp`, `Update` | Five file-scope names that DWARF does not list, and nine constants that DWARF names but the source writes as numbers. With the names, three functions of other game modes lose their bytes. |

## 3. Exact only outside their unit

ARTIST compiled most sources through unity files, and a function's bytes can depend on what stands before it. The functions
below are exact when their own file is compiled alone, but differ inside their unit, so something in that unit is not the
original's yet.

| Address | Bytes | Function | Exact in | Differs in |
|---|---|---|---|---|
| `0x82857468` | 732 | `CgsGui::GetGuiCamera` | `CgsGuiShared.cpp` | `CgsGuiUnity.cpp` |
| `0x82B57880` | 360 | `RealmcCore::String16::append` | `RealmcTrc.cpp` and 1 more | `RealmcCoreUnity.cpp` |
| `0x823ABED8` | 252 | `CgsGraphics::ImRenderer<CgsGraphics::Basic2dColouredTexturedVertex>::BeginRendering` | `CgsIm2dColTex.cpp` | `CgsGraphicsUnity.cpp` |
| `0x823F9640` | 252 | `CgsGraphics::ImRenderer<CgsGraphics::Basic2dColouredVertex>::BeginRendering` | `CgsIm2dUntex.cpp` | `CgsGraphicsUnity.cpp` |
| `0x827DC568` | 252 | `CgsGraphics::ImRenderer<CgsGraphics::BasicColouredVertex>::BeginRendering` | `CgsIm3dUntex.cpp` | `CgsGraphicsUnity.cpp` |
| `0x827DBC98` | 224 | `CgsGraphics::ImRenderer<CgsGraphics::BasicColouredTexturedVertex>::SetProgram` | `CgsIm3d.cpp` | `CgsGraphicsUnity.cpp` |
| `0x827DBD78` | 224 | `CgsGraphics::ImRenderer<CgsGraphics::BasicColouredVertex>::SetProgram` | `CgsIm3dUntex.cpp` | `CgsGraphicsUnity.cpp` |
| `0x827DBE58` | 224 | `CgsGraphics::ImRenderer<CgsGraphics::PositionOnlyVertex>::SetProgram` | `CgsIm3dZOnly.cpp` | `CgsGraphicsUnity.cpp` |
| `0x827DBF38` | 224 | `CgsGraphics::ImRenderer<CgsGraphics::Basic2dColouredTexturedVertex>::SetProgram` | `CgsIm2dColTex.cpp` | `CgsGraphicsUnity.cpp` |
| `0x827DC018` | 224 | `CgsGraphics::ImRenderer<CgsGraphics::Basic2dColouredVertex>::SetProgram` | `CgsIm2dUntex.cpp` | `CgsGraphicsUnity.cpp` |
| `0x82878EC0` | 220 | `CgsNetwork::ServerInterfacePlayerInfo::FindUserCallback` | `CgsServerInterfacePlayerInfo.cpp` | `CgsNetworkUnity.cpp` |
| `0x828A7DE0` | 220 | `CgsResource::RwRenderableResourceType::DebugValidate` | `CgsRwRenderableResourceType.cpp` | `CgsRwUnity.cpp` |
| `0x823FF848` | 176 | `renderengine::Texture::GetResourceDescriptor` | `textureresourcedescriptors.cpp` | `RenderEngineUnity.cpp` |
| `0x829149E8` | 176 | `cLionEffectManager::EffectCreate` | `LionEffectManager.cpp` | `Lion_Unity.cpp` |
| `0x823C4CB8` | 152 | `renderengine::Texture2D::GetResourceDescriptor` | `textureresourcedescriptors.cpp` | `RenderEngineUnity.cpp` |
| `0x82B555D8` | 144 | `RealmcCore::Trc::~Trc` | `RealmcIfaceBootupCheckTask.cpp` and 4 more | `RealmcCoreUnity.cpp` |
| `0x82B558F0` | 140 | `RealmcCore::String16::String16` | `RealmcIfaceBootupCheckTask.cpp` and 4 more | `RealmcCoreUnity.cpp` |
| `0x82B55508` | 120 | `RealmcCore::String16::AllocateSelf` | `RealmcIfaceBootupCheckTask.cpp` and 4 more | `RealmcCoreUnity.cpp` |
| `0x82276870` | 92 | `renderengine::VertexDescriptor::Parameters::Parameters` | `vertexdescriptorparameters.cpp` | `RenderEngineUnity.cpp` |
| `0x82B57820` | 92 | `RealmcCore::String16::String16` | `RealmcTrc.cpp` and 1 more | `RealmcCoreUnity.cpp` |

Also, some original files are split into several on the `x360` branch (`..._w1_02.cpp`, `GameStateModule_*.cpp`). Their unity
files include the parts in the original's order, and the comments there say so.

## 4. Compiler versions and settings

All sources use the XDK's compiler 14.00.6502 with `/O2 /Oi /Ob2 /GR- /GS- /Gy`. ARTIST shows that some libraries were built
differently. The table of settings, with the evidence, is `PATH_FLAGS` and `PATH_COMPILERS` in `tools/build_x360.py` on the
branch.

| Setting | Folders | Evidence |
|---|---|---|
| Compiler 14.00.2909 | the ad client (`MassiveAd/`) | ARTIST's header counts 38 objects of that build, and the folder has 38 sources |
| Compiler 14.00.6251 | the sound mixer (`NFSMix/`, `Nicotine/`) | The header counts 22 such objects; the division by a constant exists only there |
| `/Os` (for size) | physics, collision, audio, job manager, threads, file system, allocator, movie, memory card, Apt, EASTL and other EA libraries | Comparisons into `cr0`, compare trees instead of jump tables |
| `/GF-` (no string pooling) | network library, allocator, file system, memory card, audio, collision, core, sound, VP6, Apt | The same text stands several times in one object |
| `/Od` | the polygon soup job, Lua | Unoptimised code in ARTIST |
| `/EHsc` | the sound mixer | Frame pointers and handler data in front of the functions |
| `/DXM_NO_MISALIGNED_VECTOR_ACCESS` | the particle library (`Lion/`) | The form of its vector loads |
| `#pragma optimize("s", on)` | 17 files of the graphics library (`RenderEngineClub/`) | As `/Os`, but ARTIST mixes both within the library |
| `#pragma function(memset)` | `vertexdescriptor.cpp`, `protoping_x360.cpp` | ARTIST calls `memset` there instead of expanding it |
| `#pragma init_seg(compiler)` | `BrnEAThreadX360.cpp` | The thread library's start-up runs first in ARTIST |

The two functions compiled without optimisation are in group 1.

## 5. Assembly, jumps and forced inlining

**Assembly** stands in three places, each where ARTIST shows that the original wrote it too:

| Place | Instruction | Evidence |
|---|---|---|
| `GetCpuCycle` (`0x82B64558`) | `mftb` | No form of the compiler's own intrinsic gives these two instructions |
| `prefetch` (`0x82908220`) | `dcbt` | One copy, unoptimised inside an optimised unit, which the compiler does only to a function with assembly |
| `CGS_JOB_ASSERT_BREAK` (439 places) | five instructions that stop the debugger | The compiler has no intrinsic for them, and they are the same everywhere |

**Jumps.** Outside the public libraries (Lua, the network library) 27 files hold 105 `goto` statements. Some of the audio
library's stand where the debug data names the label. The others (`CSchemaAccess.cpp`, `NFSMixMap.cpp`, `sndaems.cpp`,
`DXTCompressAlgorithmFast.cpp`, `deviceparameters.cpp`, `XCamConfig.cpp` and single ones) are our reading of ARTIST's
control flow. They were not reviewed one by one.

**Forced inlining.** 138 files use `__forceinline` and 20 use `__declspec(noinline)`. About 600 of the 960 places are in the
maths headers. For 491 lines the source gives no evidence, so some of them may be unnecessary, like those removed on
2027-01-01.

## 6. Names and locals that are ours

A local's name leaves no trace in the bytes. The PS3 build's debug data lists the locals of most functions, but older matches
were not checked against it. Of the matched functions it covers:

- **1,374 use other names** for the same number of locals (`luFrame` where the original has `i`).
- **1,190 have at least one local more** than the debug data lists. Some are explained by Xbox-only code or by helpers that
  the PS3 compiler expanded; the others are ours.

`python tools/re/unlisted_locals.py` prints every one of them with the unused original names. New matches may not add to this
group.

Where no build gives a name at all, mostly in Xbox-only code and in libraries without debug data, the source says that the name
is ours (about 90 such notes in 67 files).

**One inner block read from the stack.** In `GripCurveDebugWindow::Render` (`0x8262FEC8`, 868 bytes) two locals stand in an inner
block that the debug data does not prove. ARTIST keeps one of them in a stack slot that the compiler shares only with locals
of an inner block.

**Spellings that only the bytes chose.** In three places the original's meaning is known and two ways of writing it are equally
plain, but only one gives ARTIST's code. The source says so at each place.

- `GameStateModule::ProcessGameEvents` (`0x823A0A18`, 17,744 bytes): five event ids do nothing. ARTIST's jump table shows that
  each is a written case. Each has its own `break` instead of all sharing one, and the order of three of them is ours.
- `MoviePlayer::Update` (`0x827EEFB0`, 592 bytes): a sum is written `a - (b - 1)` instead of `a - b + 1`.
- `Section::CalcDistanceFromEndOfSection`: one pair of parentheses, which `UpdateParams_UpdatePlan` (`0x82737CE8`, 1,920
  bytes) needs.

The fidelity check (`work match lint --files`) also reports lines without a citation: about 6,400 float constants without
ARTIST's address, 4,600 casts and 80 raw offsets. These are gaps in the documentation, not known errors.

## 7. What an exact verdict does not check

Every instruction, call target, constant and text of an exact function is compared with ARTIST. Three things are not:

- an access to a global variable, where only the instruction is compared and not which variable it is;
- a call to an ARTIST function that has no name yet;
- a function that the linker merged with identical ones, which can carry any of their names.

Each record in `progress/bytematch/objects/` counts such cases per function.
