# Byte matches that need a placeholder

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

## Functions compiled without optimisation

ARTIST holds two functions as unoptimised code inside objects that are optimised everywhere else: every local is
stored and read again. Only `#pragma optimize("", off)` around the function gives that. The maintainer allowed it
on 2026-12-29 for these two and no others.

| Address | Bytes | Function |
|---|---|---|
| `0x82B2C5F8` | 76 | `SocketCallback` |
| `0x82B500F8` | 452 | `EA::Allocator::GeneralAllocator::Shutdown` |

## One assert whose wording is not original

`PhotoBoothComponent::SetVisualStyle` had an assert for unknown styles: the PS3's line numbers leave the room for a
fourth arm of its switch, and the order of ARTIST's strings needs a streamed assert there. Every caller passes a
constant, so both builds fold it away and no build keeps its text. The maintainer allowed our own wording on
2026-12-29, for this one only. The source says so.

| Address | Bytes | Function that needs it |
|---|---|---|
| `0x824C1F68` | 1128 | `BrnGui::Intro::HandleIncomingEvents` |

## Asserts on ObjectPool::Prepare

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

## Two start values that no build shows

`SatNavRenderer::RenderIconsForSatNav` has two locals that nobody reads. DWARF gives their names and types. ARTIST's
code needs both to have a start value, and no build shows which: ours is zero. The maintainer allowed it on
2026-12-30, for this function only.

| Address | Bytes | Function |
|---|---|---|
| `0x8245F978` | 1972 | `BrnGui::SatNavRenderer::RenderIconsForSatNav` |

## A tenth placeholder, in one traffic unit

ARTIST keeps `KF_VEHICLE_BRAKING_FACTOR` (or one of the two 2.0 behind it) at `0x820C0E00` in the unit of the traffic
debug component, although no function there reads it. `BrnTrafficUnity2.cpp` therefore has one more labelled inline
placeholder, `PlaceholderReader_KF_VEHICLE_BRAKING_FACTOR`, never called and never emitted. The same unit does not hold
the replay stream's `REPLAY ` marker, so it did not read that header: a switch of ours,
`BRN_UNIT_WITHOUT_REPLAY_STREAM_HEADER`, leaves it out. The maintainer allowed both on 2027-01-01, for this unit only.

| Address | Bytes | Function |
|---|---|---|
| `0x82755F40` | 1520 | `BrnTraffic::Param::Initialise` |
| `0x8275D500` | 1772 | `BrnTraffic::Fuzzy::FuzzyBehaviourLogic::ResetToDefaults` |

Seven functions of the first table stand in the same unit and rely on it as well: `0x82755058`, `0x82756D48`, `0x82759D68`,
`0x8275A0F8`, `0x8275BE28`, `0x82762530` and `0x82C679C0`.

## Three functions with a detail no build shows

In each of these everything but one detail is proven, and the source marks the detail as ours. The maintainer allowed
them on 2027-01-01, for these three functions only.

| Address | Bytes | Function | What is ours |
|---|---|---|---|
| `0x8260FB60` | 3416 | `BrnPhysics::Props::PropManager::HandleContactWithLeanProp` | the values of three locals that DWARF names and nobody reads |
| `0x82301BB0` | 1156 | `BrnWorld::RaceCarEntityModule::UpdateReplayStreaming` | the names of two one-line accessors of the replay serialiser |
| `0x8275AEC0` | 1064 | `BrnTraffic::DebugComponent::DrawStuckDetection` | two statements that leave no code; DWARF and the PS3's line numbers show that something stood there |

## Values that nothing reads

ARTIST's data holds single values that no function reads and that neither DWARF nor the PS3 build names. They are
real bytes of the image, found by comparing the layout of our data with ARTIST's; without them a function addresses
what stands behind at the wrong distance. The source defines them with ARTIST's value under a provisional name that
carries the address. No code was added for them.

| Address | Value | Source | Function that needs it | Bytes |
|---|---|---|---|---|
| `0x82FAE288`, `0x82FAE289` | two zero bytes | `BrnGameModule.cpp` | `0x823C9EA8` `BrnGame::BrnGameModule::Construct` | 5116 |
| `0x8207A94C` | 0.00001 | `ICECamera.cpp` | `0x82534950` `ICE::ICEWidgetMenu::Render` | 2444 |
| `0x8202ABFC` | 5.0 | `BrnMugshotManager.cpp` | `0x82365B20` `BrnGameState::TrainingManager::RequestTraining` | 1192 |
| `0x820C4874` | 4.5 | `BrnAISteeringFan.cpp` | `0x82787E58` `BrnAI::SteeringFan::IncludeDriveCloseToPlayer` | 856 |

Six older ones of the same kind stand in the sound and physics units (`KF_UNREAD_820AA45C`, `KAF_UNREAD_820AA4CC`,
`KF_UNREAD_820AA514`, `KF_UNREAD_820AA518`, `KF_UNREAD_820AA544`, `KF_UNREAD_82FB8380`).
