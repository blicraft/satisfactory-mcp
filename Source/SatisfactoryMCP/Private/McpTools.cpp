#include "McpTools.h"

#include "Async/Async.h"
#include "UObject/UObjectGlobals.h"
#include "Misc/CoreDelegates.h"
#include "HAL/PlatformProcess.h"
#include "Dom/JsonObject.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"

#include "Engine/Engine.h"
#include "Engine/World.h"
#include "Kismet/GameplayStatics.h"
#include "CollisionQueryParams.h"
#include "EngineUtils.h"
#include "GameFramework/Pawn.h"
#include "GameFramework/PlayerController.h"

#include "FGCharacterPlayer.h"
#include "FGHealthComponent.h"
#include "Buildables/FGBuildable.h"
#include "Buildables/FGBuildableStorage.h"
#include "Buildables/FGBuildableSpaceElevator.h"
#include "Buildables/FGBuildableGeneratorFuel.h"
#include "FGInventoryComponent.h"
#include "FGRecipe.h"
#include "ItemAmount.h"
#include "Resources/FGItemDescriptor.h"
#include "Resources/FGBuildDescriptor.h"
#include "Resources/FGResourceDescriptor.h"
#include "Resources/FGResourceNode.h"
#include "Buildables/FGBuildableResourceExtractorBase.h"
#include "Buildables/FGBuildableResourceExtractor.h"
#include "FGBuildableSubsystem.h" // FNetConstructionID lives here
#include "FGLightweightBuildableSubsystem.h"
#include "FGGamePhaseManager.h"
#include "Buildables/FGBuildableFactory.h"
#include "Buildables/FGBuildableManufacturer.h"
#include "FGFactoryConnectionComponent.h"
#include "Hologram/FGConveyorAttachmentHologram.h"
#include "Hologram/FGPipelineAttachmentHologram.h"
#include "Hologram/FGPipelineHologram.h"
#include "Buildables/FGBuildablePipeline.h"
#include "FGPipeConnectionComponent.h"

#include "Hologram/FGHologram.h"
#include "Hologram/FGBuildableHologram.h"
#include "Hologram/FGSplineHologram.h"
#include "Buildables/FGBuildableConveyorBelt.h"
#include "Buildables/FGBuildableConveyorBase.h"
#include "Buildables/FGBuildableConveyorLift.h"
#include "AbstractInstanceManager.h"
#include "Hologram/FGWireHologram.h"
#include "Hologram/FGResourceExtractorHologram.h"
#include "Hologram/FGConveyorLiftHologram.h"
#include "Hologram/FGConveyorBeltHologram.h"
#include "Components/SplineComponent.h"
#include "Engine/OverlapResult.h"
#include "FGConstructDisqualifier.h"

#include <atomic>
#include "Buildables/FGBuildableGenerator.h"
#include "Buildables/FGBuildableWire.h"
#include "Buildables/FGBuildablePowerPole.h"
#include "FGPowerConnectionComponent.h"
#include "FGPowerInfoComponent.h"
#include "FGGameState.h"
#include "FGRecipeManager.h"
#include "FGSchematicManager.h"
#include "FGChatManager.h"
#include "FGBlueprintFunctionLibrary.h"
#include "UI/FGPopupWidget.h"
#include "ShoppingList/FGShoppingListComponent.h"
#include "ShoppingList/FGShoppingListObject.h"
#include "GameFramework/PlayerState.h"
#include "UObject/UnrealType.h"
#include "FGRailroadSubsystem.h"
#include "FGRailroadTimeTable.h"
#include "FGTrain.h"
#include "FGTrainStationIdentifier.h"
#include "FGTrainDockingRules.h"
#include "FGLocomotive.h"
#include "FGSaveSession.h"
#include "FGGameMode.h"
#include "FGRailroadVehicle.h"
#include "FGPortableMiner.h"
#include "Equipment/FGPortableMinerDispenser.h"
#include "Resources/FGEquipmentDescriptor.h"
#include "FGPlayerState.h"
#include "TimerManager.h"

namespace
{
	UWorld* GetGameWorld()
	{
		if (!GEngine)
		{
			return nullptr;
		}
		for (const FWorldContext& Ctx : GEngine->GetWorldContexts())
		{
			if ((Ctx.WorldType == EWorldType::Game || Ctx.WorldType == EWorldType::PIE) && Ctx.World())
			{
				return Ctx.World();
			}
		}
		return nullptr;
	}

	// True while the game swaps worlds (loading a save, returning to the menu). Tool work then would touch a
	// world being torn down (a crash Steve hit: get_chat_messages during load_game), so it is skipped.
	std::atomic<bool> GMapChanging{false};

	void WatchMapChanges()
	{
		static bool bBound = false;  // game thread only
		if (bBound) return;
		bBound = true;
		FCoreUObjectDelegates::PreLoadMap.AddLambda([](const FString&) { GMapChanging.store(true); });
		FCoreUObjectDelegates::PostLoadMapWithWorld.AddLambda([](UWorld*) { GMapChanging.store(false); });
	}

	// Runs Fn on the game thread and waits. Fn captures the caller's locals by reference, so it must never
	// run after the caller gave up: a task still waiting at the timeout is cancelled, and one already
	// running is waited for. 0 = waiting, 1 = running, 2 = done, 3 = cancelled.
	bool RunOnGameThread(TFunction<void()> Fn, float TimeoutSec = 15.f)
	{
		if (GMapChanging.load()) return false;
		auto State = MakeShared<std::atomic<int32>>(0);
		AsyncTask(ENamedThreads::GameThread, [Fn, State]()
		{
			WatchMapChanges();
			int32 Expected = 0;
			if (!State->compare_exchange_strong(Expected, 1)) return;  // the caller already gave up
			if (!GMapChanging.load() && !IsEngineExitRequested()) Fn();
			State->store(2);
		});
		const double Start = FPlatformTime::Seconds();
		while (State->load() != 2)
		{
			if (FPlatformTime::Seconds() - Start >= TimeoutSec)
			{
				int32 Expected = 0;
				if (State->compare_exchange_strong(Expected, 3)) return false;  // never started: safe to leave
			}
			FPlatformProcess::Sleep(0.002f);
		}
		return true;
	}

	TSharedPtr<FJsonObject> ParseArgs(const FString& ArgsJson)
	{
		if (ArgsJson.IsEmpty())
		{
			return MakeShared<FJsonObject>();
		}
		TSharedPtr<FJsonObject> Obj;
		const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(ArgsJson);
		FJsonSerializer::Deserialize(Reader, Obj);
		return Obj.IsValid() ? Obj : MakeShared<FJsonObject>();
	}

	// ---- tool implementations (run on game thread) ----

	FMcpToolResult ToolGetPlayerState()
	{
		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, &Result]()
		{
			APlayerController* PC = World->GetFirstPlayerController();
			APawn* Pawn = PC ? PC->GetPawn() : nullptr;
			if (!Pawn)
			{
				Result = TEXT("{\"error\":\"no player pawn\"}");
				return;
			}
			const FVector Loc = Pawn->GetActorLocation();
			const FRotator Rot = Pawn->GetActorRotation();
			FString HealthJson = TEXT("null");
			if (AFGCharacterPlayer* Char = Cast<AFGCharacterPlayer>(Pawn))
			{
				if (const UFGHealthComponent* HC = Char->GetHealthComponent())
				{
					HealthJson = FString::Printf(TEXT("%.1f"), HC->GetCurrentHealth());
				}
			}
			const FVector Vel = Pawn->GetVelocity();
			Result = FString::Printf(
				TEXT("{\"positionMeters\":{\"x\":%.2f,\"y\":%.2f,\"z\":%.2f},\"yawDegrees\":%.1f,\"health\":%s,\"velocityCmPerSec\":{\"x\":%.1f,\"y\":%.1f,\"z\":%.1f}}"),
				Loc.X / 100.0, Loc.Y / 100.0, Loc.Z / 100.0, Rot.Yaw, *HealthJson,
				Vel.X, Vel.Y, Vel.Z);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolListBuildables(const TSharedPtr<FJsonObject>& Args)
	{
		int32 MaxCount = 100;
		Args->TryGetNumberField(TEXT("max"), MaxCount);
		MaxCount = FMath::Clamp(MaxCount, 1, 1000);

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}

		FString Result;
		RunOnGameThread([&World, MaxCount, &Result]()
		{
			TArray<TSharedPtr<FJsonValue>> Items;
			int32 Total = 0;
			for (TActorIterator<AFGBuildable> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
				++Total;
				if (Items.Num() < MaxCount)
				{
					AFGBuildable* B = *It;
					if (!B || !IsValid(B) || B->IsValidLowLevelFast(true) == false) continue;
					const FVector Loc = B->GetActorLocation();
					TSharedRef<FJsonObject> Item = MakeShared<FJsonObject>();
					Item->SetStringField(TEXT("class"), B->GetClass()->GetName());
					Item->SetNumberField(TEXT("x"), Loc.X / 100.0);
					Item->SetNumberField(TEXT("y"), Loc.Y / 100.0);
					Item->SetNumberField(TEXT("z"), Loc.Z / 100.0);
					Item->SetBoolField(TEXT("hidden"), B->IsHidden());
					Items.Add(MakeShared<FJsonValueObject>(Item));
				}
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetNumberField(TEXT("totalBuildables"), Total);
			Root->SetArrayField(TEXT("items"), Items);
			FString Out;
			TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&Out);
			FJsonSerializer::Serialize(Root, Writer);
			Result = MoveTemp(Out);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FString ItemName(TSubclassOf<UFGItemDescriptor> Cls)
	{
		return Cls ? UFGItemDescriptor::GetItemName(Cls).ToString() : FString(TEXT("Unknown"));
	}

	TSharedPtr<FJsonObject> StackToJson(const FInventoryStack& S)
	{
		TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
		J->SetStringField(TEXT("item"), ItemName(S.Item.GetItemClass()));
		J->SetNumberField(TEXT("count"), S.NumItems);
		return J;
	}

	TArray<TSharedPtr<FJsonValue>> StacksToJson(const TArray<FInventoryStack>& Stacks)
	{
		TArray<TSharedPtr<FJsonValue>> Arr;
		for (const FInventoryStack& S : Stacks)
		{
			if (S.HasItems())
			{
				Arr.Add(MakeShared<FJsonValueObject>(StackToJson(S)));
			}
		}
		return Arr;
	}

	FString LowerUnicode(const FString& S)
	{
		// Shipping builds lowercase only ASCII (ToLower and ESearchCase::IgnoreCase alike);
		// do non-ASCII uppercase (Cyrillic A-Ya / Yo range) by hand, then let ToLower handle the rest.
		FString Out = S;
		for (TCHAR& C : Out)
		{
			if (C >= 0x0410 && C <= 0x042F) { C = static_cast<TCHAR>(C + 0x20); }
			else if (C == 0x0401) { C = 0x0451; }
		}
		return Out.ToLower();
	}

	FString FinishJson(TSharedRef<FJsonObject> Root)
	{
		FString Out;
		const TSharedRef<TJsonWriter<>> W = TJsonWriterFactory<>::Create(&Out);
		FJsonSerializer::Serialize(Root, W);
		return Out;
	}

	FMcpToolResult ToolBuildablesSummary()
	{
		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, &Result]()
		{
			TMap<FString, int32> Counts;
			int32 Total = 0;
			for (TActorIterator<AFGBuildable> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
				++Total;
				Counts.FindOrAdd((*It)->GetClass()->GetName())++;
			}
			TArray<TPair<FString, int32>> Pairs;
			for (auto& P : Counts)
			{
				Pairs.Add(P);
			}
			Pairs.Sort([](const TPair<FString, int32>& A, const TPair<FString, int32>& B) { return A.Value > B.Value; });
			TArray<TSharedPtr<FJsonValue>> Arr;
			for (const auto& P : Pairs)
			{
				TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
				J->SetStringField(TEXT("class"), P.Key);
				J->SetNumberField(TEXT("count"), P.Value);
				Arr.Add(MakeShared<FJsonValueObject>(J));
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetNumberField(TEXT("totalBuildables"), Total);
			Root->SetArrayField(TEXT("byClass"), Arr);
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolFindBuildables(const TSharedPtr<FJsonObject>& Args)
	{
		FString NameFilter;
		Args->TryGetStringField(TEXT("name"), NameFilter);
		NameFilter = NameFilter.ToLower();
		double NX = 0, NY = 0, NZ = 0;
		const bool bNear = Args->TryGetNumberField(TEXT("near_x"), NX)
			&& Args->TryGetNumberField(TEXT("near_y"), NY)
			&& Args->TryGetNumberField(TEXT("near_z"), NZ);
		double Radius = 100.0;
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		int32 Limit = 50;
		Args->TryGetNumberField(TEXT("limit"), Limit);
		Limit = FMath::Clamp(Limit, 1, 500);

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, &NameFilter, bNear, NX, NY, NZ, Radius, Limit, &Result]()
		{
			const FVector Center(NX * 100.0, NY * 100.0, NZ * 100.0);
			TArray<TSharedPtr<FJsonValue>> Items;
			int32 Matches = 0;
			for (TActorIterator<AFGBuildable> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
				const FString Cls = (*It)->GetClass()->GetName();
				if (!NameFilter.IsEmpty() && !Cls.Contains(NameFilter, ESearchCase::IgnoreCase))
				{
					continue;
				}
				const FVector Loc = (*It)->GetActorLocation();
				if (bNear && FVector::Dist(Loc, Center) > Radius * 100.0)
				{
					continue;
				}
				++Matches;
				if (Items.Num() < Limit)
				{
					TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
					J->SetStringField(TEXT("class"), Cls);
					J->SetNumberField(TEXT("x"), Loc.X / 100.0);
					J->SetNumberField(TEXT("y"), Loc.Y / 100.0);
					J->SetNumberField(TEXT("z"), Loc.Z / 100.0);
					Items.Add(MakeShared<FJsonValueObject>(J));
				}
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetNumberField(TEXT("totalMatches"), Matches);
			Root->SetArrayField(TEXT("items"), Items);
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolPlayerInventory()
	{
		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, &Result]()
		{
			APlayerController* PC = World->GetFirstPlayerController();
			AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
			if (!Char || !Char->GetInventory())
			{
				Result = TEXT("{\"error\":\"no player inventory\"}");
				return;
			}
			TArray<FInventoryStack> Stacks;
			Char->GetInventory()->GetInventoryStacks(Stacks, false);
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetNumberField(TEXT("usedSlots"), Stacks.Num());
			Root->SetArrayField(TEXT("items"), StacksToJson(Stacks));
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolListStorages(const TSharedPtr<FJsonObject>& Args)
	{
		int32 Limit = 25;
		Args->TryGetNumberField(TEXT("limit"), Limit);
		Limit = FMath::Clamp(Limit, 1, 200);
		bool bIncludeEmpty = false;
		Args->TryGetBoolField(TEXT("include_empty"), bIncludeEmpty);
		double NX = 0, NY = 0, NZ = 0;
		const bool bNear = Args->TryGetNumberField(TEXT("near_x"), NX)
			&& Args->TryGetNumberField(TEXT("near_y"), NY)
			&& Args->TryGetNumberField(TEXT("near_z"), NZ);
		double Radius = 200.0;
		Args->TryGetNumberField(TEXT("radius_m"), Radius);

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, Limit, bIncludeEmpty, bNear, NX, NY, NZ, Radius, &Result]()
		{
			const FVector Center(NX * 100.0, NY * 100.0, NZ * 100.0);
			TArray<TSharedPtr<FJsonValue>> Items;
			int32 Total = 0;
			for (TActorIterator<AFGBuildableStorage> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
				const FVector Loc = (*It)->GetActorLocation();
				if (bNear && FVector::Dist(Loc, Center) > Radius * 100.0)
				{
					continue;
				}
				++Total;
				if (Items.Num() >= Limit)
				{
					continue;
				}
				TArray<FInventoryStack> Stacks;
				// GetStorageInventory() AVs with drifted headers; enumerate components instead.
				TArray<UFGInventoryComponent*> Invs;
				(*It)->GetComponents<UFGInventoryComponent>(Invs);
				for (UFGInventoryComponent* Inv : Invs)
				{
					if (Inv) Inv->GetInventoryStacks(Stacks, false);
				}
				if (!bIncludeEmpty && Stacks.Num() == 0)
				{
					continue;
				}
				TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
				J->SetStringField(TEXT("class"), (*It)->GetClass()->GetName());
				J->SetNumberField(TEXT("x"), Loc.X / 100.0);
				J->SetNumberField(TEXT("y"), Loc.Y / 100.0);
				J->SetNumberField(TEXT("z"), Loc.Z / 100.0);
				J->SetArrayField(TEXT("items"), StacksToJson(Stacks));
				Items.Add(MakeShared<FJsonValueObject>(J));
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetNumberField(TEXT("totalStorages"), Total);
			Root->SetArrayField(TEXT("storages"), Items);
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolSetPaused(const TSharedPtr<FJsonObject>& Args)
	{
		double X = 0, Y = 0, Z = 0, Radius = 20.0;
		bool bPaused = true;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y) || !Args->TryGetNumberField(TEXT("z"), Z))
		{
			return {true, TEXT("{\"error\":\"x,y,z (meters) required\"}")};
		}
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		Args->TryGetBoolField(TEXT("paused"), bPaused);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, X, Y, Z, Radius, bPaused, &Result]()
		{
			const FVector C(X * 100.0, Y * 100.0, Z * 100.0);
			int32 N = 0;
			TArray<TSharedPtr<FJsonValue>> Arr;
			for (TActorIterator<AFGBuildableManufacturer> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It)) continue;
				if (FVector::Dist((*It)->GetActorLocation(), C) > Radius * 100.0) continue;
				(*It)->SetIsProductionPaused(bPaused);
				++N;
				if (Arr.Num() < 40)
				{
					const FVector L = (*It)->GetActorLocation() / 100.0;
					TSharedRef<FJsonObject> O = MakeShared<FJsonObject>();
					O->SetStringField(TEXT("class"), (*It)->GetClass()->GetName());
					O->SetNumberField(TEXT("x"), FMath::RoundToDouble(L.X * 10) / 10);
					O->SetNumberField(TEXT("y"), FMath::RoundToDouble(L.Y * 10) / 10);
					O->SetNumberField(TEXT("z"), FMath::RoundToDouble(L.Z * 10) / 10);
					Arr.Add(MakeShared<FJsonValueObject>(O));
				}
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetBoolField(TEXT("paused"), bPaused);
			Root->SetNumberField(TEXT("count"), N);
			Root->SetArrayField(TEXT("machines"), Arr);
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	// Dec 30, Steve: "a belt should not clip with anything including other belts". The game lets a player build
	// through a yellow "clipping may occur" warning (a soft disqualifier); the mod did too. For belts, lifts and
	// conveyor poles that warning now blocks the build like a hard one. Initializing stays UI noise.
	// build_belt allow_clip: ONLY to put a belt back exactly as it was (a reroute that found no clean path).
	// Steve's rule covers new belts; callers must never use it for one. Set and cleared around one build_belt call.
	static bool GMcpAllowClip = false;

	static bool McpTolerable(TSubclassOf<UFGConstructDisqualifier> D, const AFGHologram* H)
	{
		if (!D) return false;
		if (GMcpAllowClip && UFGConstructDisqualifier::GetIsSoftDisqualifier(D)) return true;
		const FString N = LowerUnicode(D->GetName());
		if (N.Contains(TEXT("initializing"))) return true;
		if (!UFGConstructDisqualifier::GetIsSoftDisqualifier(D)) return false;
		const bool bConveyor = H && (H->IsA(AFGConveyorBeltHologram::StaticClass()) || H->IsA(AFGConveyorLiftHologram::StaticClass())
			|| LowerUnicode(H->GetClass()->GetName()).Contains(TEXT("conveyorpole")));
		return !(bConveyor && (N.Contains(TEXT("clearance")) || N.Contains(TEXT("encroach"))));
	}

	FMcpToolResult ToolFindClipping(const TSharedPtr<FJsonObject>& Args)
	{
		// Dec 30, Steve: "a belt should not clip with anything including other belts". Read-only: walks each belt's
		// spline every 0.5 m (leaving 1.2 m at each end, where it meets its connectors) and asks the physics scene
		// what a belt-sized box there overlaps: other belts, machines, lifts, poles, foundations, walls, the ground.
		double X = 0, Y = 0, Radius = 150.0;
		double Limit = 60;
		Args->TryGetNumberField(TEXT("x"), X);
		Args->TryGetNumberField(TEXT("y"), Y);
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		Args->TryGetNumberField(TEXT("limit"), Limit);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, X, Y, Radius, Limit, &Result]()
		{
			const FVector2D C(X * 100.0, Y * 100.0);
			TArray<TSharedPtr<FJsonValue>> Out;
			int32 Belts = 0, Clipping = 0;
			const FCollisionShape Box = FCollisionShape::MakeBox(FVector(20.0, 45.0, 12.0));
			FCollisionObjectQueryParams Obj(FCollisionObjectQueryParams::AllObjects);
			for (TActorIterator<AFGBuildableConveyorBelt> It(World); It; ++It)
			{
				AFGBuildableConveyorBelt* Belt = *It;
				if (!Belt || !IsValid(Belt)) continue;
				if (FVector2D::Distance(FVector2D(Belt->GetActorLocation()), C) > Radius * 100.0) continue;
				USplineComponent* Sp = Belt->GetSplineComponent();
				if (!Sp) continue;
				++Belts;
				const float Len = Sp->GetSplineLength();
				TSet<FString> Hits;
				TArray<TSharedPtr<FJsonValue>> HitRows;  // the first hit with each thing, and how far along the belt
				FVector First = FVector::ZeroVector;
				FCollisionQueryParams Q(SCENE_QUERY_STAT(McpClip), false, Belt);
				// The machines a belt is attached to are touched at its ends by design: not a clip.
				TArray<AActor*> Ends;
				for (UFGFactoryConnectionComponent* E : { Belt->GetConnection0(), Belt->GetConnection1() })
				{
					if (E && E->GetConnection() && E->GetConnection()->GetOuterBuildable()) Ends.Add(E->GetConnection()->GetOuterBuildable());
				}
				for (float D = 120.0f; D <= Len - 120.0f; D += 50.0f)
				{
					const FVector P = Sp->GetLocationAtDistanceAlongSpline(D, ESplineCoordinateSpace::World) + FVector(0, 0, 10.0);
					const FQuat R = Sp->GetQuaternionAtDistanceAlongSpline(D, ESplineCoordinateSpace::World);
					TArray<FOverlapResult> Ov;
					World->OverlapMultiByObjectType(Ov, P, R, Obj, Box, Q);
					for (const FOverlapResult& O : Ov)
					{
						AActor* A = O.GetActor();
						if (!A || A == Belt) continue;
						// Most buildings are drawn as instances of one shared actor: ask it whose this one is. Dec 31: the
						// Blood clip checker found no foundation where this said "foundation/wall": it was lifts, mergers and poles.
						if (AAbstractInstanceManager* AIM = Cast<AAbstractInstanceManager>(A))
						{
							FInstanceHandle Handle;
							AActor* Owner = AIM->ResolveOverlap(O, Handle) ? AAbstractInstanceManager::GetOwnerByHandle(Handle) : nullptr;
							if (Owner == Belt) continue;
							if (Owner && Owner->IsA(AFGBuildable::StaticClass())) A = Owner;
						}
						if (Ends.Contains(A) && (D < 300.0f || D > Len - 300.0f)) continue;
						FString Name = A->GetClass()->GetName();
						if (A->IsA(APawn::StaticClass()) || Name.Contains(TEXT("Hologram")) || Name.Contains(TEXT("Character"))) continue;
						// A merger or splitter at the belt's own end is drawn as an instance: touched there by design.
						if (Name.Contains(TEXT("AbstractInstance")) && (D < 250.0f || D > Len - 250.0f)) continue;
						if (Name.Contains(TEXT("Landscape")) || Name.Contains(TEXT("WorldGrid"))) Name = TEXT("ground");
						else if (Name.Contains(TEXT("Lightweight")) || Name.Contains(TEXT("AbstractInstance"))) Name = TEXT("foundation/wall");
						else if (Name.Contains(TEXT("StaticMeshActor"))) Name = TEXT("rock/terrain");
						if (Hits.Num() == 0) First = P;
						if (!Hits.Contains(Name))
						{
							TSharedRef<FJsonObject> HR = MakeShared<FJsonObject>();
							HR->SetNumberField(TEXT("atM"), FMath::RoundToDouble(D / 10.0) / 10.0);
							HR->SetStringField(TEXT("with"), Name);
							HitRows.Add(MakeShared<FJsonValueObject>(HR));
						}
						Hits.Add(Name);
					}
				}
				if (Hits.Num() == 0) continue;
				++Clipping;
				if (Out.Num() >= (int32)Limit) continue;
				const FVector L = Belt->GetActorLocation() / 100.0;
				TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
				J->SetNumberField(TEXT("x"), FMath::RoundToDouble(L.X * 10) / 10);
				J->SetNumberField(TEXT("y"), FMath::RoundToDouble(L.Y * 10) / 10);
				J->SetNumberField(TEXT("z"), FMath::RoundToDouble(L.Z * 10) / 10);
				J->SetNumberField(TEXT("lengthM"), FMath::RoundToDouble(Len / 10.0) / 10.0);
				TSharedRef<FJsonObject> F = MakeShared<FJsonObject>();
				F->SetNumberField(TEXT("x"), FMath::RoundToDouble(First.X / 10.0) / 10.0);
				F->SetNumberField(TEXT("y"), FMath::RoundToDouble(First.Y / 10.0) / 10.0);
				F->SetNumberField(TEXT("z"), FMath::RoundToDouble(First.Z / 10.0) / 10.0);
				J->SetObjectField(TEXT("firstHit"), F);
				TArray<TSharedPtr<FJsonValue>> HA;
				for (const FString& H : Hits) HA.Add(MakeShared<FJsonValueString>(H));
				J->SetArrayField(TEXT("clipsWith"), HA);
				J->SetArrayField(TEXT("hits"), HitRows);
				const FVector E = Sp->GetLocationAtDistanceAlongSpline(Len, ESplineCoordinateSpace::World) / 100.0;
				TSharedRef<FJsonObject> EJ = MakeShared<FJsonObject>();
				EJ->SetNumberField(TEXT("x"), FMath::RoundToDouble(E.X * 10) / 10);
				EJ->SetNumberField(TEXT("y"), FMath::RoundToDouble(E.Y * 10) / 10);
				EJ->SetNumberField(TEXT("z"), FMath::RoundToDouble(E.Z * 10) / 10);
				J->SetObjectField(TEXT("end"), EJ);
				Out.Add(MakeShared<FJsonValueObject>(J));
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetNumberField(TEXT("belts"), Belts);
			Root->SetNumberField(TEXT("clipping"), Clipping);
			Root->SetArrayField(TEXT("items"), Out);
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	// Dec 31, Steve: "transfer the automated wiring to the space elevator". Pays the current phase from the player's
	// inventory with the Elevator's own drop-in function, which takes only what the phase still needs.
	FMcpToolResult ToolElevatorPay(const TSharedPtr<FJsonObject>& Args)
	{
		FString Item;
		Args->TryGetStringField(TEXT("item"), Item);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, &Item, &Result]()
		{
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			APlayerController* PC = World->GetFirstPlayerController();
			AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
			UFGInventoryComponent* Inv = Char ? Char->GetInventory() : nullptr;
			AFGGamePhaseManager* PM = AFGGamePhaseManager::Get(World);
			AFGBuildableSpaceElevator* Elevator = nullptr;
			for (TActorIterator<AFGBuildableSpaceElevator> It(World); It; ++It)
			{
				if (IsValid(*It)) { Elevator = *It; break; }
			}
			const TCHAR* Why = !Inv ? TEXT("no player inventory") : !Elevator ? TEXT("there's no Space Elevator built yet")
				: (!PM || !PM->GetTargetGamePhase()) ? TEXT("the Space Elevator isn't working toward a phase right now") : nullptr;
			if (Why)
			{
				Root->SetStringField(TEXT("error"), Why);
				Result = FinishJson(Root);
				return;
			}
			TSharedRef<FJsonObject> Paid = MakeShared<FJsonObject>();
			TArray<FRemainingPhaseCost> Rem;
			PM->GetRemainingPhaseCosts(Rem);
			for (const FRemainingPhaseCost& C : Rem)
			{
				if (!C.ItemClass || C.RemainingCost <= 0) continue;
				const FString Name = UFGItemDescriptor::GetItemName(C.ItemClass).ToString();
				if (!Item.IsEmpty() && !Name.Equals(Item, ESearchCase::IgnoreCase)) continue;
				const int32 Before = Inv->GetNumItems(C.ItemClass);
				int32 Left = C.RemainingCost;
				for (int32 i = 0; i < Inv->GetSizeLinear() && Left > 0; ++i)
				{
					FInventoryStack Stack;
					if (!Inv->GetStackFromIndex(i, Stack) || !Stack.HasItems() || Stack.Item.GetItemClass() != C.ItemClass) continue;
					const int32 Had = Inv->GetNumItems(C.ItemClass);
					Elevator->PayOffFromInventory(Inv, i);
					Left -= Had - Inv->GetNumItems(C.ItemClass);
				}
				const int32 Moved = Before - Inv->GetNumItems(C.ItemClass);
				if (Moved > 0) Paid->SetNumberField(Name, Moved);
			}
			Root->SetObjectField(TEXT("paid"), Paid);
			Root->SetBoolField(TEXT("ready"), Elevator->IsReadyToUpgrade());
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolSetClock(const TSharedPtr<FJsonObject>& Args)
	{
		// Dec 30, Steve: "You can also underclock machines to be 100 percent efficient". The machine's own clock
		// slider: 1-100% needs nothing, above 100% needs Power Shards (clamped to what its shards allow).
		double X = 0, Y = 0, Z = 0, Radius = 1.0, Percent = 100.0;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y) || !Args->TryGetNumberField(TEXT("z"), Z)
			|| !Args->TryGetNumberField(TEXT("percent"), Percent))
		{
			return {true, TEXT("{\"error\":\"x,y,z (meters) and percent required\"}")};
		}
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, X, Y, Z, Radius, Percent, &Result]()
		{
			const FVector C(X * 100.0, Y * 100.0, Z * 100.0);
			AFGBuildableFactory* Best = nullptr;
			double BestD = Radius * 100.0;
			for (TActorIterator<AFGBuildableFactory> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It) || !(*It)->GetCanChangePotential()) continue;
				const double D = FVector::Dist((*It)->GetActorLocation(), C);
				if (D <= BestD) { Best = *It; BestD = D; }
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			if (!Best)
			{
				Root->SetStringField(TEXT("error"), TEXT("no machine with a clock within radius_m"));
			}
			else
			{
				const float Want = FMath::Clamp((float)(Percent / 100.0), Best->GetCurrentMinPotential(), Best->GetCurrentMaxPotential());
				Best->SetPendingPotential(Want);
				const FVector L = Best->GetActorLocation() / 100.0;
				Root->SetStringField(TEXT("class"), Best->GetClass()->GetName());
				Root->SetNumberField(TEXT("x"), FMath::RoundToDouble(L.X * 10) / 10);
				Root->SetNumberField(TEXT("y"), FMath::RoundToDouble(L.Y * 10) / 10);
				Root->SetNumberField(TEXT("z"), FMath::RoundToDouble(L.Z * 10) / 10);
				Root->SetNumberField(TEXT("clockPercent"), FMath::RoundToDouble(Want * 1000.0) / 10.0);
				Root->SetNumberField(TEXT("maxPercent"), FMath::RoundToDouble(Best->GetCurrentMaxPotential() * 1000.0) / 10.0);
				Root->SetStringField(TEXT("note"), TEXT("takes effect when the current production cycle ends"));
			}
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolSetRecipe(const TSharedPtr<FJsonObject>& Args)
	{
		double X = 0, Y = 0, Z = 0;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y) || !Args->TryGetNumberField(TEXT("z"), Z))
		{
			return {true, TEXT("{\"error\":\"x,y,z (meters) required\"}")};
		}
		FString Product;
		if (!Args->TryGetStringField(TEXT("product"), Product) || Product.IsEmpty())
		{
			return {true, TEXT("{\"error\":\"product (localized substring) required\"}")};
		}
		double Radius = 10.0;
		Args->TryGetNumberField(TEXT("radius_m"), Radius);

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, X, Y, Z, Radius, &Product, &Result]()
		{
			const FVector C(X * 100.0, Y * 100.0, Z * 100.0);
			AFGBuildableFactory* Mach = nullptr;
			float Best = 1e30f;
			for (TActorIterator<AFGBuildableFactory> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
				const float D = FVector::Dist((*It)->GetActorLocation(), C);
				if (D < Best) { Best = D; Mach = *It; }
			}
			if (!Mach || Best > Radius * 100.0)
			{
				Result = FString::Printf(TEXT("{\"error\":\"no factory within %.0f m\"}"), Radius);
				return;
			}
			AFGBuildableManufacturer* Manu = Cast<AFGBuildableManufacturer>(Mach);
			if (!Manu)
			{
				Result = FString::Printf(TEXT("{\"error\":\"nearest is not a manufacturer\",\"class\":\"%s\"}"), *Mach->GetClass()->GetName());
				return;
			}
			TArray<TSubclassOf<UFGRecipe>> Available;
			Manu->GetAvailableRecipes(Available);
			const FString PF = LowerUnicode(Product);
			FString ChosenName, Candidates;
			TSubclassOf<UFGRecipe> Chosen = nullptr;
			for (TSubclassOf<UFGRecipe> RC : Available)
			{
				const UFGRecipe* RCD0 = RC ? RC.GetDefaultObject() : nullptr;
				if (!RCD0) continue;
				for (const FItemAmount& P : RCD0->GetProducts())
				{
					const FString PN = ItemName(P.ItemClass);
					if (LowerUnicode(PN).Contains(PF))
					{
						Chosen = RC; ChosenName = PN; break;
					}
				}
				if (Chosen) break;
			}
			if (!Chosen)
			{
				for (TSubclassOf<UFGRecipe> RC : Available)
				{
					const UFGRecipe* RCD0 = RC ? RC.GetDefaultObject() : nullptr;
					if (!RCD0) continue;
					for (const FItemAmount& P : RCD0->GetProducts()) { Candidates += ItemName(P.ItemClass) + TEXT("; "); }
				}
				Result = FString::Printf(TEXT("{\"error\":\"product not in machine recipes\",\"available\":[\"%s\"]}"), *Candidates);
				return;
			}
			Manu->SetRecipe(Chosen);
			Result = FString::Printf(TEXT("{\"recipeSet\":true,\"machine\":\"%s\",\"product\":\"%s\"}"), *Mach->GetClass()->GetName(), *ChosenName);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolGroundZ(const TSharedPtr<FJsonObject>& Args)
	{
		double X = 0, Y = 0;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y))
		{
			return {true, TEXT("{\"error\":\"x,y (meters) required\"}")};
		}
		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		bool bSkip = false;  // skip_machines: see through machines, boxes, belts (floors still count)
		Args->TryGetBoolField(TEXT("skip_machines"), bSkip);
		FString Result;
		RunOnGameThread([&World, X, Y, bSkip, &Result]()
		{
			FHitResult Hit;
			const FVector Start(X * 100.0, Y * 100.0, 50000.0);
			const FVector End(X * 100.0, Y * 100.0, -50000.0);
			FCollisionQueryParams Q(SCENE_QUERY_STAT(McpGroundZ), false);
			bool bHit = World->LineTraceSingleByChannel(Hit, Start, End, ECC_WorldStatic, Q);
			// A long belt's planner read a box's lid as a cliff (Dec 29): trace again past buildable actors.
			for (int32 k = 0; bSkip && bHit && k < 12 && Hit.GetActor() && Hit.GetActor()->IsA(AFGBuildable::StaticClass()); ++k)
			{
				Q.AddIgnoredActor(Hit.GetActor());
				bHit = World->LineTraceSingleByChannel(Hit, Start, End, ECC_WorldStatic, Q);
			}
			if (bHit)
			{
				Result = FString::Printf(TEXT("{\"groundZ_m\":%.2f,\"hit\":\"%s\"}"), Hit.ImpactPoint.Z / 100.0,
					Hit.GetActor() ? *Hit.GetActor()->GetClass()->GetName() : TEXT("?"));
			}
			else
			{
				Result = TEXT("{\"groundZ_m\":null}");
			}
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	// Heights over an area in one call, for planning a long belt (Dec 29): floor = terrain or foundations (machines,
	// boxes and belts seen through), top = the first thing hit, so top above floor means something stands there.
	FMcpToolResult ToolGroundGrid(const TSharedPtr<FJsonObject>& Args)
	{
		double X0 = 0, Y0 = 0, X1 = 0, Y1 = 0, Step = 4.0;
		if (!Args->TryGetNumberField(TEXT("x0"), X0) || !Args->TryGetNumberField(TEXT("y0"), Y0) ||
			!Args->TryGetNumberField(TEXT("x1"), X1) || !Args->TryGetNumberField(TEXT("y1"), Y1))
		{
			return {true, TEXT("{\"error\":\"x0,y0,x1,y1 (meters) required\"}")};
		}
		Args->TryGetNumberField(TEXT("step_m"), Step);
		Step = FMath::Max(1.0, Step);
		if (X1 < X0) Swap(X0, X1);
		if (Y1 < Y0) Swap(Y0, Y1);
		const int32 NX = FMath::FloorToInt((X1 - X0) / Step) + 1, NY = FMath::FloorToInt((Y1 - Y0) / Step) + 1;
		if ((int64)NX * NY > 40000)
		{
			return {true, FString::Printf(TEXT("{\"error\":\"too many samples (%d x %d, at most 40000): use a bigger step_m\"}"), NX, NY)};
		}
		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, X0, Y0, Step, NX, NY, &Result]()
		{
			FString Floor, Top;
			Floor.Reserve(NX * NY * 7);
			Top.Reserve(NX * NY * 7);
			for (int32 j = 0; j < NY; ++j)
			{
				for (int32 i = 0; i < NX; ++i)
				{
					const FVector Start((X0 + i * Step) * 100.0, (Y0 + j * Step) * 100.0, 50000.0);
					const FVector End(Start.X, Start.Y, -50000.0);
					FCollisionQueryParams Q(SCENE_QUERY_STAT(McpGroundGrid), false);
					FHitResult Hit;
					bool bHit = World->LineTraceSingleByChannel(Hit, Start, End, ECC_WorldStatic, Q);
					const FString T = bHit ? FString::Printf(TEXT("%.1f"), Hit.ImpactPoint.Z / 100.0) : TEXT("null");
					for (int32 k = 0; bHit && k < 12 && Hit.GetActor() && Hit.GetActor()->IsA(AFGBuildable::StaticClass()); ++k)
					{
						Q.AddIgnoredActor(Hit.GetActor());
						bHit = World->LineTraceSingleByChannel(Hit, Start, End, ECC_WorldStatic, Q);
					}
					const FString F = bHit ? FString::Printf(TEXT("%.1f"), Hit.ImpactPoint.Z / 100.0) : TEXT("null");
					const TCHAR* Sep = (i == 0 && j == 0) ? TEXT("") : TEXT(",");
					Floor += Sep + F;
					Top += Sep + T;
				}
			}
			Result = FString::Printf(TEXT("{\"x0\":%.2f,\"y0\":%.2f,\"step\":%.2f,\"nx\":%d,\"ny\":%d,\"floor\":[%s],\"top\":[%s]}"),
				X0, Y0, Step, NX, NY, *Floor, *Top);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolResourceNodes(const TSharedPtr<FJsonObject>& Args)
	{
		int32 Limit = 60;
		Args->TryGetNumberField(TEXT("limit"), Limit);
		Limit = FMath::Clamp(Limit, 1, 2000);
		double NX = 0, NY = 0, Radius = 0.0;
		bool bNear = Args->TryGetNumberField(TEXT("near_x"), NX) && Args->TryGetNumberField(TEXT("near_y"), NY);
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		FString ResFilter;
		Args->TryGetStringField(TEXT("resource"), ResFilter);

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, Limit, bNear, NX, NY, Radius, &ResFilter, &Result]()
		{
			static const TCHAR* PurityNames[] = { TEXT("Impure"), TEXT("Normal"), TEXT("Pure") };
			TArray<TSharedPtr<FJsonValue>> Items;
			int32 Total = 0;
			const FString RF = LowerUnicode(ResFilter);
			for (TActorIterator<AFGResourceNode> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
				const FVector LocPre = (*It)->GetActorLocation();
				if (bNear && Radius > 0.0) { const double ddx = LocPre.X / 100.0 - NX, ddy = LocPre.Y / 100.0 - NY; if (ddx*ddx + ddy*ddy > Radius*Radius) continue; }
				++Total;
				if (Items.Num() >= Limit)
				{
					continue;
				}
				const FString ResName = ItemName((*It)->GetResourceClass());
				if (!RF.IsEmpty() && !LowerUnicode(ResName).Contains(RF)) continue;
				const int32 Purity = (int32)(*It)->GetResourcePurity();
				TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
				J->SetStringField(TEXT("resource"), ItemName((*It)->GetResourceClass()));
				J->SetStringField(TEXT("purity"), Purity >= 0 && Purity < 3 ? PurityNames[Purity] : TEXT("Unknown"));
				// Hand-mining deposits are resource nodes too, but a Miner can't go on one ("Must be placed on a
				// Resource Node!"): say which is which.
				J->SetStringField(TEXT("kind"), (*It)->GetClass()->GetName().Contains(TEXT("Deposit")) ? TEXT("deposit") : TEXT("node"));
				const FVector Loc = (*It)->GetActorLocation();
				J->SetNumberField(TEXT("x"), Loc.X / 100.0);
				J->SetNumberField(TEXT("y"), Loc.Y / 100.0);
				J->SetNumberField(TEXT("z"), Loc.Z / 100.0);
				Items.Add(MakeShared<FJsonValueObject>(J));
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetNumberField(TEXT("totalNodes"), Total);
			Root->SetArrayField(TEXT("nodes"), Items);
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolListRecipes(const TSharedPtr<FJsonObject>& Args)
	{
		FString Filter;
		Args->TryGetStringField(TEXT("item"), Filter);
		Filter = LowerUnicode(Filter);
		int32 Limit = 40;
		Args->TryGetNumberField(TEXT("limit"), Limit);
		Limit = FMath::Clamp(Limit, 1, 300);
		int32 Mode = 2; // 0=count only, 1=+product names, 2=full with ingredients
		Args->TryGetNumberField(TEXT("mode"), Mode);

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, &Filter, Limit, Mode, &Result]()
		{
			// NOTE: do NOT go through AFGGameState::GetRecipeManager() - its member layout
			// differs between our headers (CL491125) and the running game (CL513885).
			// Enumerate recipe classes directly instead (engine calls only, ABI-safe).
			auto AmountsToJson = [](const TArray<FItemAmount>& Amounts)
			{
				TArray<TSharedPtr<FJsonValue>> Arr;
				for (const FItemAmount& A : Amounts)
				{
					TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
					J->SetStringField(TEXT("item"), ItemName(A.ItemClass));
					J->SetNumberField(TEXT("count"), A.Amount);
					Arr.Add(MakeShared<FJsonValueObject>(J));
				}
				return Arr;
			};
			TArray<TSharedPtr<FJsonValue>> Items;
			int32 Matches = 0;
			UClass* RecipeBase = UFGRecipe::StaticClass();
			for (TObjectIterator<UClass> It; It; ++It)
			{
				UClass* RClass = *It;
				if (!RClass || !IsValid(RClass) || RClass->IsValidLowLevelFast(true) == false) continue;
				if (!RClass || RClass == RecipeBase || !RClass->IsChildOf(RecipeBase))
				{
					continue;
				}
				if (RClass->HasAnyClassFlags(EClassFlags::CLASS_Abstract | EClassFlags::CLASS_Deprecated))
				{
					continue;
				}
				const UFGRecipe* CDO = RClass->GetDefaultObject<UFGRecipe>();
				if (!CDO)
				{
					continue;
				}
				FString ProdNamesLower;
				const TArray<FItemAmount>* Products = nullptr;
				if (Mode >= 1)
				{
					Products = &CDO->GetProducts();
					for (const FItemAmount& P : *Products)
					{
						ProdNamesLower += LowerUnicode(ItemName(P.ItemClass)) + TEXT(";");
					}
					if (!Filter.IsEmpty() && !ProdNamesLower.Contains(Filter, ESearchCase::IgnoreCase))
					{
						continue;
					}
				}
				else
				{
					if (!Filter.IsEmpty())
					{
						continue; // filter requires names
					}
				}
				++Matches;
				if (Items.Num() >= Limit)
				{
					continue;
				}
				TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
				J->SetStringField(TEXT("recipe"), RClass ? RClass->GetName() : TEXT("?"));
				if (Mode >= 1 && Products)
				{
					J->SetArrayField(TEXT("products"), AmountsToJson(*Products));
					// Mark buildable recipes: product descriptor carries a hologram class,
					// so the build/build_belt tools can drive it through the game pipeline.
					for (const FItemAmount& P : *Products)
					{
						UClass* PCls = P.ItemClass;
						if (PCls && PCls->IsChildOf(UFGBuildDescriptor::StaticClass()))
						{
							UClass* HC = UFGBuildDescriptor::GetHologramClass(TSubclassOf<UFGBuildDescriptor>(PCls));
							if (HC)
							{
								J->SetBoolField(TEXT("buildable"), true);
								J->SetStringField(TEXT("hologram"), HC->GetName());
								break;
							}
						}
					}
				}
				if (Mode >= 2)
				{
					J->SetArrayField(TEXT("ingredients"), AmountsToJson(CDO->GetIngredients()));
				}
				Items.Add(MakeShared<FJsonValueObject>(J));
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetNumberField(TEXT("totalRecipes"), Matches);
			Root->SetArrayField(TEXT("items"), Items);
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	UClass* FindClassByPattern(UClass* Base, const FString& Pattern, TArray<FString>& OutNearMatches)
	{
		const FString P = LowerUnicode(Pattern);
		UClass* Best = nullptr;
		for (TObjectIterator<UClass> It; It; ++It)
		{
			UClass* C = *It;
			if (!C || !IsValid(C) || C->IsValidLowLevelFast(true) == false) continue;
			if (!C || C == Base || !C->IsChildOf(Base))
			{
				continue;
			}
			if (C->HasAnyClassFlags(EClassFlags::CLASS_Abstract | EClassFlags::CLASS_Deprecated))
			{
				continue;
			}
			const FString CName = LowerUnicode(C->GetName());
			if (CName == P)
			{
				return C; // exact class name wins immediately
			}
			if (CName.Contains(P))
			{
				if (!Best)
				{
					Best = C;
				}
				if (OutNearMatches.Num() < 8)
				{
					OutNearMatches.Add(C->GetName());
				}
			}
		}
		return Best;
	}

	TSubclassOf<UFGItemDescriptor> FindItemDescriptor(const FString& Query, TArray<FString>& OutNearMatches)
	{
		const FString Q = LowerUnicode(Query);
		UClass* Exact = nullptr;
		UClass* Partial = nullptr;
		for (TObjectIterator<UClass> It; It; ++It)
		{
			UClass* C = *It;
			if (!C || !IsValid(C) || C->IsValidLowLevelFast(true) == false) continue;
			if (!C || !C->IsChildOf(UFGItemDescriptor::StaticClass()))
			{
				continue;
			}
			if (C->HasAnyClassFlags(EClassFlags::CLASS_Abstract))
			{
				continue;
			}
			const FString Disp = LowerUnicode(UFGItemDescriptor::GetItemName(C).ToString());
			const FString CName = LowerUnicode(C->GetName());
			if (Disp == Q || CName == Q)
			{
				Exact = C;
				break;
			}
			if (!Partial && (Disp.Contains(Q) || CName.Contains(Q)))
			{
				Partial = C;
			}
			if ((Disp.Contains(Q) || CName.Contains(Q)) && OutNearMatches.Num() < 8)
			{
				OutNearMatches.Add(UFGItemDescriptor::GetItemName(C).ToString());
			}
		}
		return (Exact ? Exact : Partial);
	}

	FMcpToolResult ToolGiveItem(const TSharedPtr<FJsonObject>& Args)
	{
		FString ItemQuery;
		if (!Args->TryGetStringField(TEXT("item"), ItemQuery) || ItemQuery.IsEmpty())
		{
			return {true, TEXT("{\"error\":\"item (display name or class) required\"}")};
		}
		int32 Count = 1;
		Args->TryGetNumberField(TEXT("count"), Count);
		if (Count < 0) { Count = FMath::Clamp(Count, -10000, -1); }
		else { Count = FMath::Clamp(Count, 1, 10000); }
		double NX = 0, NY = 0, NZ = 0;
		const bool bStorage = Args->TryGetNumberField(TEXT("storage_x"), NX)
			&& Args->TryGetNumberField(TEXT("storage_y"), NY)
			&& Args->TryGetNumberField(TEXT("storage_z"), NZ);

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, &ItemQuery, Count, bStorage, NX, NY, NZ, &Result]()
		{
			TArray<FString> Near;
			TSubclassOf<UFGItemDescriptor> Desc = FindItemDescriptor(ItemQuery, Near);
			if (!Desc)
			{
				FString List;
				for (const FString& N : Near) { List += N + TEXT("; "); }
				Result = FString::Printf(TEXT("{\"error\":\"item not found\",\"nearMatches\":[\"%s\"]}"), *List);
				return;
			}
			UFGInventoryComponent* TargetInv = nullptr;
			auto PropInv=[&](AActor* A,const TCHAR* Name)->UFGInventoryComponent*
			{
				for (TFieldIterator<FObjectProperty> Pit(A->GetClass()); Pit; ++Pit)
				{
					if (FCString::Stricmp(*Pit->GetName(), Name) == 0)
					{
						UObject* V = Pit->GetObjectPropertyValue(A);
						return Cast<UFGInventoryComponent>(V);
					}
				}
				return nullptr;
			};
			if (bStorage)
			{
				const FVector Center(NX * 100.0, NY * 100.0, NZ * 100.0);
				// fuel generators within 15 m win over storages at any distance
				for (TActorIterator<AFGBuildableGeneratorFuel> It(World); It; ++It)
				{
					if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
					const float D = FVector::Dist((*It)->GetActorLocation(), Center);
					if (D < 1500.f)
					{
						// NEVER call GetFuelInventory()/PropInv here: virtuals on generator
						// subclasses AV-crash with our older headers. Components are safe.
						TArray<UFGInventoryComponent*> Invs;
						(*It)->GetComponents<UFGInventoryComponent>(Invs);
						for (UFGInventoryComponent* I : Invs)
						{
							if (I) { TargetInv = I; break; }
						}
						if (TargetInv) break;
					}
				}
			}
			if (bStorage)
			{
				if (!TargetInv)
				{
					const FVector Center(NX * 100.0, NY * 100.0, NZ * 100.0);
					float BestDist = TNumericLimits<float>::Max();
					for (TActorIterator<AFGBuildableStorage> It(World); It; ++It)
					{
						if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
						const float D = FVector::Dist((*It)->GetActorLocation(), Center);
						// GetStorageInventory()/PropInv AV with older headers: components only.
						UFGInventoryComponent* SI = nullptr;
						{
							TArray<UFGInventoryComponent*> Invs;
							(*It)->GetComponents<UFGInventoryComponent>(Invs);
							for (UFGInventoryComponent* I : Invs) { if (I) { SI = I; break; } }
						}
						if (D < BestDist && SI)
						{
							BestDist = D;
							TargetInv = SI;
						}
					}
					if (!TargetInv)
					{
						// generators: fill the fuel inventory when pointing at one
						for (TActorIterator<AFGBuildableGeneratorFuel> It(World); It; ++It)
						{
							if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
							const float D = FVector::Dist((*It)->GetActorLocation(), Center);
								if (D < 3000.f)
								{
									TArray<UFGInventoryComponent*> Invs;
									(*It)->GetComponents<UFGInventoryComponent>(Invs);
									for (UFGInventoryComponent* I : Invs)
									{
										if (I) { TargetInv = I; break; }
									}
									if (TargetInv) break;
								}
						}
					}
					if (!TargetInv)
					{
						APlayerController* PC0 = World->GetFirstPlayerController();
						AFGCharacterPlayer* Ch0 = PC0 ? Cast<AFGCharacterPlayer>(PC0->GetPawn()) : nullptr;
						if (Ch0) TargetInv = Ch0->GetInventory(); // fell back to player inventory, caller can move it via UI/belt
					}
				}
			}
			else
			{
				APlayerController* PC = World->GetFirstPlayerController();
				AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
				TargetInv = Char ? Char->GetInventory() : nullptr;
			}
			if (!TargetInv)
			{
				Result = TEXT("{\"error\":\"no target inventory\"}");
				return;
			}
			const FInventoryItem Item(Desc);
			if (Count < 0)
			{
				const int32 Want = -Count;
				const int32 Have = TargetInv->GetNumItems(Desc);
				const int32 Rem = FMath::Min(Want, Have);
				if (Rem > 0) { TargetInv->Remove(Desc, Rem); }
				Result = FString::Printf(TEXT("{\"item\":\"%s\",\"removed\":%d,\"requested\":%d}"), *UFGItemDescriptor::GetItemName(Desc).ToString(), Rem, Want);
			}
			else
			{
				int32 Added = 0;
				for (int32 i = 0; i < Count; ++i)
				{
					if (!TargetInv->AddItem(Item))
					{
						break;
					}
					++Added;
				}
				const AActor* Tgt = TargetInv->GetOwner();
				const FString TgtCls = Tgt ? Tgt->GetClass()->GetName() : TEXT("?");
				const FString DbgInv = FString::Printf(TEXT("size=%d,begun=%d,reg=%d,items=%d"),
					TargetInv->GetSizeLinear(),
					Tgt && Tgt->HasActorBegunPlay() ? 1 : 0,
					TargetInv->IsRegistered() ? 1 : 0,
					TargetInv->GetNumItems(Desc));
				Result = FString::Printf(TEXT("{\"item\":\"%s\",\"added\":%d,\"requested\":%d,\"target\":\"%s\",\"bStorage\":%s,\"dbg\":\"%s\"}"), *UFGItemDescriptor::GetItemName(Desc).ToString(), Added, Count, *TgtCls, bStorage ? TEXT("true") : TEXT("false"), *DbgInv);
			}
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	// =====================================================================
	// Hologram build pipeline - everything is built exactly like the player
	// does it with the build gun: spawn hologram from recipe, feed it hit
	// results (placement/snap/ground logic runs inside game code), step
	// multi-step placement ("clicks"), validate through the game's own
	// rules and finally Construct() - which spawns the real buildable(s)
	// with proper spline geometry, connector snapping, power linking and
	// child support poles.
	// =====================================================================

	FHitResult MakePointHit(const FVector& Pos, AActor* TargetActor, const FVector& Normal)
	{
		// This engine build's FHitResult identifies the hit actor via HitObjectHandle
		// (FActorInstanceHandle); there is no Actor/bStartInside/TraceTag member.
		FHitResult Hit;
		Hit.Init(Pos, Pos);
		Hit.bBlockingHit = true;
		Hit.Time = 0.f;
		Hit.Distance = 0.f;
		Hit.Location = Pos;
		Hit.ImpactPoint = Pos;
		Hit.Normal = Normal.GetSafeNormal();
		Hit.ImpactNormal = Hit.Normal;
		if (TargetActor)
		{
			Hit.HitObjectHandle = FActorInstanceHandle(TargetActor);
		}
		return Hit;
	}

	// Resolve a user query ("smelter", "Conveyor Belt Mk1", "Build_SmelterMk1"...) to a
	// recipe whose product is a build descriptor with a hologram class.
	bool ResolveBuildRecipe(const FString& Query, TSubclassOf<UFGRecipe>& OutRecipe, FString& OutProduct, TArray<FString>& Near)
	{
		const FString Q = LowerUnicode(Query);
		UClass* RecipeBase = UFGRecipe::StaticClass();
		TSubclassOf<UFGRecipe> Partial = nullptr;
		// Some buildables have a lift-mounted twin with the same display name (Recipe_...SplitterLift_C).
		// Unless the query asks for "lift", prefer the plain recipe: the twin must sit on a conveyor lift
		// and no milestone lists it, so it fails placement and has no unlock to report.
		const bool bWantLift = Q.Contains(TEXT("lift"));
		TSubclassOf<UFGRecipe> LiftTwin = nullptr;
		FString LiftTwinProduct;
		for (TObjectIterator<UClass> It; It; ++It)
		{
			UClass* RClass = *It;
			if (!RClass || !IsValid(RClass) || RClass->IsValidLowLevelFast(true) == false) continue;
			if (!RClass || RClass == RecipeBase || !RClass->IsChildOf(RecipeBase)) continue;
			if (RClass->HasAnyClassFlags(EClassFlags::CLASS_Abstract | EClassFlags::CLASS_Deprecated)) continue;
			const UFGRecipe* CDO = RClass->GetDefaultObject<UFGRecipe>();
			if (!CDO) continue;
			for (const FItemAmount& P : CDO->GetProducts())
			{
				UClass* PCls = P.ItemClass;
				if (!PCls || !PCls->IsChildOf(UFGBuildDescriptor::StaticClass())) continue;
				if (!UFGBuildDescriptor::GetHologramClass(TSubclassOf<UFGBuildDescriptor>(PCls))) continue;
				const FString Disp = LowerUnicode(UFGItemDescriptor::GetItemName(PCls).ToString());
				const FString CName = LowerUnicode(PCls->GetName());
				if (Disp == Q || CName == Q)
				{
					if (!bWantLift && RClass->GetName().Contains(TEXT("Lift")))
					{
						if (!LiftTwin) { LiftTwin = RClass; LiftTwinProduct = UFGItemDescriptor::GetItemName(PCls).ToString(); }
						continue;
					}
					OutRecipe = RClass;
					OutProduct = UFGItemDescriptor::GetItemName(PCls).ToString();
					return true;
				}
				if (Disp.Contains(Q) || CName.Contains(Q))
				{
					if (!Partial) Partial = RClass;
					if (Near.Num() < 8) Near.Add(UFGItemDescriptor::GetItemName(PCls).ToString());
				}
			}
		}
		if (LiftTwin)
		{
			OutRecipe = LiftTwin;
			OutProduct = LiftTwinProduct;
			return true;
		}
		if (Partial)
		{
			OutRecipe = Partial;
			const UFGRecipe* CDO = Partial->GetDefaultObject<UFGRecipe>();
			OutProduct = (CDO && !CDO->GetProducts().IsEmpty()) ? ItemName(CDO->GetProducts()[0].ItemClass) : FString();
			return true;
		}
		return false;
	}

	// ---------- Fair play: tech tree, costs and in-game notices ----------
	// On by default (mcp.ini "fair_play=false" turns it off). Building refuses anything not
	// unlocked in this save or not affordable from the player's inventory, wires and poles are
	// paid for, and the cheat tools (give_item, spawn_buildable, teleport, set_phase...) are off.
	// Game managers are reached through reflection only (ABI-safe, see list_recipes).
	std::atomic<bool> GFairPlay{true};

	FProperty* FindProp(UObject* O, const TCHAR* Name)
	{
		return O ? O->GetClass()->FindPropertyByName(FName(Name)) : nullptr;
	}

	bool ReadBoolProp(UObject* O, const TCHAR* Name)
	{
		FBoolProperty* P = CastField<FBoolProperty>(FindProp(O, Name));
		return P ? P->GetPropertyValue_InContainer(O) : false;
	}

	FString ReadTextProp(UObject* O, const TCHAR* Name)
	{
		FTextProperty* P = CastField<FTextProperty>(FindProp(O, Name));
		return P ? P->GetPropertyValue_InContainer(O).ToString() : FString();
	}

	template <typename ActorT>
	ActorT* FirstActor(UWorld* World)
	{
		for (TActorIterator<ActorT> It(World); It; ++It)
		{
			if (*It && IsValid(*It)) return *It;
		}
		return nullptr;
	}

	// Call a UFUNCTION taking one class/object argument and returning bool.
	bool CallBoolWithClassArg(UObject* O, const TCHAR* Fn, UClass* Arg, bool Default)
	{
		UFunction* F = O ? O->FindFunction(FName(Fn)) : nullptr;
		if (!F) return Default;
		TArray<uint8> Buf;
		Buf.SetNumZeroed(FMath::Max<int32>(F->ParmsSize, 1));
		bool bSet = false;
		for (TFieldIterator<FProperty> It(F); It && It->HasAnyPropertyFlags(CPF_Parm); ++It)
		{
			if (It->HasAnyPropertyFlags(CPF_ReturnParm)) continue;
			if (FObjectPropertyBase* OP = CastField<FObjectPropertyBase>(*It))
			{
				OP->SetObjectPropertyValue_InContainer(Buf.GetData(), Arg);
				bSet = true;
				break;
			}
		}
		if (!bSet) return Default;
		O->ProcessEvent(F, Buf.GetData());
		FBoolProperty* RP = CastField<FBoolProperty>(F->GetReturnProperty());
		return RP ? RP->GetPropertyValue_InContainer(Buf.GetData()) : Default;
	}

	// Call a UFUNCTION whose only output is an array of classes (e.g. GetAllSchematics).
	void CallGetClassArray(UObject* O, const TCHAR* Fn, TArray<UClass*>& Out)
	{
		UFunction* F = O ? O->FindFunction(FName(Fn)) : nullptr;
		if (!F) return;
		TArray<uint8> Buf;
		Buf.SetNumZeroed(FMath::Max<int32>(F->ParmsSize, 1));
		for (TFieldIterator<FProperty> It(F); It && It->HasAnyPropertyFlags(CPF_Parm); ++It) It->InitializeValue_InContainer(Buf.GetData());
		O->ProcessEvent(F, Buf.GetData());
		for (TFieldIterator<FProperty> It(F); It && It->HasAnyPropertyFlags(CPF_Parm); ++It)
		{
			if (FArrayProperty* AP = CastField<FArrayProperty>(*It))
			{
				FScriptArrayHelper H(AP, AP->ContainerPtrToValuePtr<void>(Buf.GetData()));
				for (int32 i = 0; i < H.Num(); ++i)
				{
					if (UClass* C = *reinterpret_cast<UClass**>(H.GetRawPtr(i))) Out.Add(C);
				}
			}
		}
		for (TFieldIterator<FProperty> It(F); It && It->HasAnyPropertyFlags(CPF_Parm); ++It) It->DestroyValue_InContainer(Buf.GetData());
	}

	// Call a UFUNCTION that takes one class and returns item amounts (GetPaidOffCostFor, GetCost), by reflection.
	TMap<FString, int32> CallItemAmounts(UObject* O, const TCHAR* Fn, UClass* Arg)
	{
		TMap<FString, int32> Out;
		UFunction* F = O ? O->FindFunction(FName(Fn)) : nullptr;
		if (!F || !Arg) return Out;
		TArray<uint8> Buf;
		Buf.SetNumZeroed(FMath::Max<int32>(F->ParmsSize, 1));
		for (TFieldIterator<FProperty> It(F); It && It->HasAnyPropertyFlags(CPF_Parm); ++It) It->InitializeValue_InContainer(Buf.GetData());
		for (TFieldIterator<FProperty> It(F); It && It->HasAnyPropertyFlags(CPF_Parm); ++It)
		{
			if (FClassProperty* CP = CastField<FClassProperty>(*It)) CP->SetObjectPropertyValue_InContainer(Buf.GetData(), Arg);
		}
		O->ProcessEvent(F, Buf.GetData());
		for (TFieldIterator<FProperty> It(F); It && It->HasAnyPropertyFlags(CPF_Parm); ++It)
		{
			FArrayProperty* AP = CastField<FArrayProperty>(*It);
			FStructProperty* SP = AP ? CastField<FStructProperty>(AP->Inner) : nullptr;
			if (!SP || SP->Struct != FItemAmount::StaticStruct()) continue;
			FScriptArrayHelper H(AP, AP->ContainerPtrToValuePtr<void>(Buf.GetData()));
			for (int32 i = 0; i < H.Num(); ++i)
			{
				const FItemAmount* A = reinterpret_cast<const FItemAmount*>(H.GetRawPtr(i));
				if (A && A->ItemClass) Out.FindOrAdd(ItemName(A->ItemClass)) += A->Amount;
			}
		}
		for (TFieldIterator<FProperty> It(F); It && It->HasAnyPropertyFlags(CPF_Parm); ++It) It->DestroyValue_InContainer(Buf.GetData());
		return Out;
	}

	bool IsRecipeUnlocked(UWorld* World, TSubclassOf<UFGRecipe> Recipe)
	{
		// Unknown (manager or function missing) counts as unlocked rather than blocking everything.
		return CallBoolWithClassArg(FirstActor<AFGRecipeManager>(World), TEXT("IsRecipeAvailable"), Recipe.Get(), true);
	}

	// Which milestone / HUB upgrade / MAM research unlocks a recipe, in words. Empty if unknown.
	FString UnlockedBy(UWorld* World, UClass* Recipe)
	{
		TArray<UClass*> Schematics;
		CallGetClassArray(FirstActor<AFGSchematicManager>(World), TEXT("GetAllSchematics"), Schematics);
		FString Fallback;
		for (UClass* S : Schematics)
		{
			UObject* CDO = S ? S->GetDefaultObject() : nullptr;
			FArrayProperty* UP = CastField<FArrayProperty>(FindProp(CDO, TEXT("mUnlocks")));
			if (!UP) continue;
			FScriptArrayHelper UH(UP, UP->ContainerPtrToValuePtr<void>(CDO));
			bool bHit = false;
			for (int32 i = 0; i < UH.Num() && !bHit; ++i)
			{
				UObject* Unlock = *reinterpret_cast<UObject**>(UH.GetRawPtr(i));
				FArrayProperty* RP = CastField<FArrayProperty>(FindProp(Unlock, TEXT("mRecipes")));
				if (!RP) continue;
				FScriptArrayHelper RH(RP, RP->ContainerPtrToValuePtr<void>(Unlock));
				for (int32 k = 0; k < RH.Num(); ++k)
				{
					if (*reinterpret_cast<UClass**>(RH.GetRawPtr(k)) == Recipe) { bHit = true; break; }
				}
			}
			if (!bHit) continue;
			FString Name = ReadTextProp(CDO, TEXT("mDisplayName"));
			if (Name.IsEmpty()) Name = S->GetName();
			FString Kind;
			FProperty* TyP = FindProp(CDO, TEXT("mType"));
			if (FEnumProperty* EP = CastField<FEnumProperty>(TyP))
			{
				const int64 V = EP->GetUnderlyingProperty()->GetSignedIntPropertyValue(EP->ContainerPtrToValuePtr<void>(CDO));
				Kind = EP->GetEnum()->GetNameStringByValue(V);
			}
			else if (FByteProperty* BP = CastField<FByteProperty>(TyP))
			{
				Kind = BP->Enum ? BP->Enum->GetNameStringByValue(BP->GetPropertyValue_InContainer(CDO)) : FString();
			}
			Kind.ReplaceInline(TEXT("EST_"), TEXT(""));
			int32 Tier = 0;
			if (FIntProperty* IP = CastField<FIntProperty>(FindProp(CDO, TEXT("mTechTier")))) Tier = IP->GetPropertyValue_InContainer(CDO);
			FString Text;
			if (Kind == TEXT("Tutorial")) Text = FString::Printf(TEXT("HUB upgrade '%s'"), *Name);
			else if (Kind == TEXT("Milestone")) Text = FString::Printf(TEXT("Tier %d milestone '%s'"), Tier, *Name);
			else if (Kind == TEXT("MAM")) Text = FString::Printf(TEXT("MAM research '%s'"), *Name);
			else if (Kind == TEXT("Alternate")) Text = FString::Printf(TEXT("alternate recipe '%s' (hard drive)"), *Name);
			else Text = FString::Printf(TEXT("'%s' (%s)"), *Name, *Kind);
			if (Kind == TEXT("Cheat") || Kind == TEXT("Custom")) { if (Fallback.IsEmpty()) Fallback = Text; continue; }
			return Text;
		}
		return Fallback;
	}

	UFGInventoryComponent* PlayerInventory(UWorld* World)
	{
		APlayerController* PC = World ? World->GetFirstPlayerController() : nullptr;
		AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
		return Char ? Char->GetInventory() : nullptr;
	}

	// The game's No Build Cost (the session cheat or the player's Advanced Game Setting): building is free then.
	// The mod checks and charges build costs itself, so it must ask (Steve turned it on; the mod kept charging).
	bool FreeBuilds(UWorld* World)
	{
		UFGInventoryComponent* Inv = PlayerInventory(World);
		return Inv && Inv->GetNoBuildCost();
	}

	// Ingredients (times Mult) the player's inventory lacks; empty when affordable.
	TArray<TSharedPtr<FJsonValue>> MissingItems(UWorld* World, TSubclassOf<UFGRecipe> Recipe, int32 Mult)
	{
		TArray<TSharedPtr<FJsonValue>> Out;
		const UFGRecipe* CDO = Recipe ? Recipe.GetDefaultObject() : nullptr;
		if (!CDO) return Out;
		UFGInventoryComponent* Inv = PlayerInventory(World);
		for (const FItemAmount& C : CDO->GetIngredients())
		{
			if (!C.ItemClass) continue;
			const int32 Need = C.Amount * FMath::Max(1, Mult);
			const int32 Have = Inv ? Inv->GetNumItems(C.ItemClass) : 0;
			if (Have >= Need) continue;
			TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
			J->SetStringField(TEXT("item"), ItemName(C.ItemClass));
			J->SetNumberField(TEXT("need"), Need);
			J->SetNumberField(TEXT("have"), Have);
			Out.Add(MakeShared<FJsonValueObject>(J));
		}
		return Out;
	}

	void ChargePlayer(UWorld* World, TSubclassOf<UFGRecipe> Recipe, int32 Mult)
	{
		const UFGRecipe* CDO = Recipe ? Recipe.GetDefaultObject() : nullptr;
		UFGInventoryComponent* Inv = PlayerInventory(World);
		if (!CDO || !Inv || Mult <= 0) return;
		for (const FItemAmount& C : CDO->GetIngredients())
		{
			if (C.ItemClass) Inv->Remove(C.ItemClass, C.Amount * Mult);
		}
	}

	// Empty when fair play allows building this now; otherwise a JSON error saying what is needed.
	FString FairPlayBlock(UWorld* World, TSubclassOf<UFGRecipe> Recipe, const FString& What, int32 Mult = 1)
	{
		if (!GFairPlay || !Recipe) return FString();
		TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
		J->SetStringField(TEXT("what"), What);
		if (!IsRecipeUnlocked(World, Recipe))
		{
			J->SetStringField(TEXT("error"), TEXT("locked"));
			const FString By = UnlockedBy(World, Recipe.Get());
			if (!By.IsEmpty()) J->SetStringField(TEXT("unlockedBy"), By);
			return FinishJson(J);
		}
		TArray<TSharedPtr<FJsonValue>> Miss = FreeBuilds(World) ? TArray<TSharedPtr<FJsonValue>>() : MissingItems(World, Recipe, Mult);
		if (Miss.Num() > 0)
		{
			J->SetStringField(TEXT("error"), TEXT("not enough materials"));
			J->SetArrayField(TEXT("missing"), Miss);
			return FinishJson(J);
		}
		return FString();
	}

	TSubclassOf<UFGRecipe> RecipeFor(const TCHAR* Query)
	{
		TSubclassOf<UFGRecipe> R = nullptr;
		FString Product;
		TArray<FString> Near;
		return ResolveBuildRecipe(Query, R, Product, Near) ? R : nullptr;
	}

	// Power lines are priced per started 25 m (an approximation of the build gun's cost).
	int32 WireUnits(double LengthCm) { return FMath::Max(1, FMath::CeilToInt(LengthCm / 2500.0)); }

	FString HoloDisqualifierText(AFGHologram* H)
	{
		TArray<TSubclassOf<UFGConstructDisqualifier>> Disqs;
		H->GetConstructDisqualifiers(Disqs);
		FString Out;
		for (TSubclassOf<UFGConstructDisqualifier> D : Disqs)
		{
			if (!D) continue;
			const FString Name = D->GetName();
			const FString Text = UFGConstructDisqualifier::GetDisqualifyingText(D).ToString();
			if (!Out.IsEmpty()) Out += TEXT("; ");
			Out += Name + (Text.IsEmpty() ? FString() : FString::Printf(TEXT(" (%s)"), *Text));
		}
		return Out;
	}

	// Validate + construct + reconcile build cost against the player inventory.
	// Destroys the hologram on every path. Returns a JSON result string.
	FString FinishHoloBuild(AFGHologram* H, UWorld* World, const FString& Label, bool bDryRun = false)
	{
		if (!H) return FString::Printf(TEXT("{\"error\":\"%s: hologram spawn failed\"}"), *Label);

		APlayerController* PC = World->GetFirstPlayerController();
		AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
		UFGInventoryComponent* Inv = Char ? Char->GetInventory() : nullptr;

		// The game keeps FGCDInitializing on the disqualifier list until the hologram
		// has ticked a few times after spawn. We run synchronously on the game thread,
		// so pump the hologram's own Tick() (public virtual, exported) to fast-forward
		// that initialization instead of waiting for real frames.
		for (int32 t = 0; t < 60; ++t)
		{
			H->ValidatePlacementAndCost(Inv);
			if (H->CanConstruct()) break;
			TArray<TSubclassOf<UFGConstructDisqualifier>> DqNow;
			H->GetConstructDisqualifiers(DqNow);
			bool bInitializing = false;
			for (TSubclassOf<UFGConstructDisqualifier> D : DqNow)
			{
				if (D && (LowerUnicode(D->GetName()).Contains(TEXT("initializing")) || UFGConstructDisqualifier::GetIsSoftDisqualifier(D)))
				{
					bInitializing = true;
					break;
				}
			}
			if (!bInitializing) break;
			if (!H->HasActorBegunPlay())
			{
				H->DispatchBeginPlay();
			}
			H->Tick(0.05f);
		}

		H->ValidatePlacementAndCost(Inv);
		if (bDryRun)
		{
			const FString Dq = HoloDisqualifierText(H);
			// Mirror the real path: init/soft disqualifiers do not block construction.
			bool bValid = H->CanConstruct();
			if (!bValid)
			{
				TArray<TSubclassOf<UFGConstructDisqualifier>> DqDry;
				H->GetConstructDisqualifiers(DqDry);
				bValid = DqDry.Num() > 0;
				for (TSubclassOf<UFGConstructDisqualifier> D : DqDry)
				{
					if (!D || !McpTolerable(D, H))
					{
						bValid = false;
						break;
					}
				}
			}
			const FVector HL = H->GetActorLocation();
			H->Destroy();
			return FString::Printf(TEXT("{\"dryRun\":true,\"valid\":%s,\"reasons\":\"%s\",\"at\":{\"x\":%.2f,\"y\":%.2f,\"z\":%.2f}}"),
				bValid ? TEXT("true") : TEXT("false"), *Dq, HL.X / 100.0, HL.Y / 100.0, HL.Z / 100.0);
		}
		if (!H->CanConstruct())
		{
			// FGCDInitializing is UI noise: Construct() succeeds without it cleared
			// (verified live). Soft disqualifiers (yellow clearance warnings) are
			// buildable in vanilla too. Only when EVERY remaining reason is init/soft
			// do we reset the list and construct; genuine hard rejections still fail.
			TArray<TSubclassOf<UFGConstructDisqualifier>> DqSoft;
			H->GetConstructDisqualifiers(DqSoft);
			bool bOnlyInit = DqSoft.Num() > 0;
			for (TSubclassOf<UFGConstructDisqualifier> D : DqSoft)
			{
				if (!D || !McpTolerable(D, H))
				{
					bOnlyInit = false;
					break;
				}
			}
			if (bOnlyInit)
			{
				H->ResetConstructDisqualifiers();
				H->SetPlacementMaterialState(EHologramMaterialState::HMS_OK);
			}
			else
			{
				const FString Dq = HoloDisqualifierText(H);
				H->Destroy();
				return FString::Printf(TEXT("{\"error\":\"placement rejected by game rules\",\"holoClass\":\"%s\",\"reasons\":\"%s\"}"),
					*H->GetClass()->GetName(), *Dq);
			}
		}

		// Snapshot cost items before Construct so we can tell whether the game
		// itself deducted them; deduct only any shortfall ourselves afterwards.
		const TArray<FItemAmount> Cost = H->GetCost(true);
		TMap<UClass*, int32> BeforeByClass;
		if (Inv)
		{
			for (const FItemAmount& C : Cost)
			{
				UClass* IC = C.ItemClass;
				if (IC && !BeforeByClass.Contains(IC)) BeforeByClass.Add(IC, Inv->GetNumItems(C.ItemClass));
			}
		}

		TArray<AActor*> Children;
		AActor* Built = nullptr;
		UWorld* BuildWorld = H->GetWorld();
		const FVector HoloPos = H->GetActorLocation();
		auto DoConstructOnce = [&](void) -> AActor*
		{
			// A default FNetConstructionID{-1,0,0} never gets its construction ACK,
			// which can leave spawned buildables in limbo (ghost builds: Construct
			// returns an actor that vanishes right after). Mint a real id like the
			// game's build gun does.
			FNetConstructionID NetID;
			if (AFGBuildableSubsystem* Sub = AFGBuildableSubsystem::Get(H))
				NetID = Sub->GetNewNetConstructionID();
			TArray<AActor*> Kids;
			AActor* B = nullptr;
			if (AFGBuildableHologram* BH = Cast<AFGBuildableHologram>(H))
				B = BH->Construct(Kids, NetID);
			else
				B = H->Construct(Kids, NetID);
			Children.Append(Kids);
			return B;
		};
		auto SeenInWorld = [&](void) -> bool
		{
			for (TActorIterator<AFGBuildable> It(BuildWorld); It; ++It)
			{
				if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
				const AFGBuildable* B = *It;
 if (!B || !IsValid(B) || B->IsValidLowLevelFast(true) == false) continue;
				if (IsValid(B) && FVector::DistSquared2D(B->GetActorLocation(), HoloPos) < 900.f)
					return true;
			}
			// Lightweight classes (foundations, walls...) are stored as instances
			// in the subsystem - no actor is left behind on purpose. Check there too.
			if (AFGLightweightBuildableSubsystem* LW = AFGLightweightBuildableSubsystem::Get(BuildWorld))
			{
				for (const auto& Kv : LW->GetAllLightweightBuildableInstances())
				{
					for (const FRuntimeBuildableInstanceData& D : Kv.Value)
					{
						if (!D.BuiltWithRecipe) continue;
						if (FVector::DistSquared2D(D.Transform.GetTranslation(), HoloPos) < 900.f)
							return true;
					}
				}
			}
			return false;
		};
		Built = DoConstructOnce();
		bool bSeen = SeenInWorld();
		if (!bSeen)
		{
			// ghost retry: construct once more with a fresh net id
			Built = DoConstructOnce();
			bSeen = SeenInWorld();
		}
		const bool bVerified = bSeen || (Built && IsValid(Built));
		H->Destroy();

		if (!bVerified)
		{
			FString Dbg = TEXT("null");
			int32 TotalBuildables = 0;
			for (TActorIterator<AFGBuildable> It(BuildWorld); It; ++It)
			{
				if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
				++TotalBuildables;
			}
			if (Built && IsValid(Built))
			{
				const FVector BL = Built->GetActorLocation();
				Dbg = FString::Printf(TEXT("loc=%.1f,%.1f,%.1f root=%d begun=%d"),
					BL.X / 100.0, BL.Y / 100.0, BL.Z / 100.0,
					Built->GetRootComponent() ? 1 : 0, Built->HasActorBegunPlay() ? 1 : 0);
			}
			return FString::Printf(TEXT("{\"error\":\"%s: construct produced no registered actor (ghost)\",\"gotClass\":\"%s\",\"builtInfo\":\"%s\",\"worldBuildables\":%d}"),
				*Label, Built ? *Built->GetClass()->GetName() : TEXT("null"), *Dbg, TotalBuildables);
		}

		int32 Deducted = 0;
		if (Inv && !FreeBuilds(World))
		{
			for (const FItemAmount& C : Cost)
			{
				UClass* IC = C.ItemClass;
				if (!IC) continue;
				const int32 Before = BeforeByClass.Contains(IC) ? BeforeByClass[IC] : Inv->GetNumItems(C.ItemClass);
				const int32 Now = Inv->GetNumItems(C.ItemClass);
				const int32 Removed = Before - Now;
				if (Removed < C.Amount)
				{
					Inv->Remove(C.ItemClass, C.Amount - Removed);
					Deducted += C.Amount - Removed;
				}
			}
		}

		const bool bHasBuilt = Built && IsValid(Built);
		const FVector Loc = bHasBuilt ? Built->GetActorLocation() : HoloPos;
		const FString Cls = bHasBuilt ? Built->GetClass()->GetName() : TEXT("lightweight-instance");
		return FString::Printf(TEXT("{\"built\":\"%s\",\"at\":{\"x\":%.1f,\"y\":%.1f,\"z\":%.1f},\"yaw\":%.0f,\"children\":%d,\"extraCostDeducted\":%d}"),
			*Cls, Loc.X / 100.0, Loc.Y / 100.0, Loc.Z / 100.0,
			bHasBuilt ? Built->GetActorRotation().Yaw : 0.f, Children.Num(), Deducted);
	}

	FMcpToolResult ToolUpgrade(const TSharedPtr<FJsonObject>& Args)
	{
		// Dec 31, Steve: "rusty needs the tools to upgrade belts". The build gun's own upgrade: aim the better piece at
		// the old one, build it over it, let the game hand over items and connections, then dismantle the old one.
		// The old piece only goes once the new one stands.
		FString Query, NameFilter;
		double X = 0, Y = 0, Z = 0, Radius = 1.0;
		bool bDry = false;
		if (!Args->TryGetStringField(TEXT("query"), Query) || Query.IsEmpty() || !Args->TryGetNumberField(TEXT("x"), X)
			|| !Args->TryGetNumberField(TEXT("y"), Y) || !Args->TryGetNumberField(TEXT("z"), Z))
		{
			return {true, TEXT("{\"error\":\"query (the better piece, e.g. 'Conveyor Belt Mk.2') and x,y,z (meters, the old piece's spot) required\"}")};
		}
		Args->TryGetStringField(TEXT("name"), NameFilter);
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		Args->TryGetBoolField(TEXT("dry_run"), bDry);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, &Query, &NameFilter, X, Y, Z, Radius, bDry, &Result]()
		{
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			auto Fail = [&](const FString& Why) { Root->SetStringField(TEXT("error"), Why); Result = FinishJson(Root); };
			TSubclassOf<UFGRecipe> Recipe = nullptr;
			FString Product;
			TArray<FString> Near;
			if (!ResolveBuildRecipe(Query, Recipe, Product, Near)) { Fail(TEXT("no buildable recipe matched")); return; }
			const FString Block = FairPlayBlock(World, Recipe, Product);
			if (!Block.IsEmpty()) { Result = Block; return; }

			APlayerController* PC = World->GetFirstPlayerController();
			AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
			UFGInventoryComponent* Inv = Char ? Char->GetInventory() : nullptr;
			const FVector C(X * 100.0, Y * 100.0, Z * 100.0);
			AFGHologram* H = AFGHologram::SpawnHologramFromRecipe(Recipe, Char ? (AActor*)Char : (AActor*)World->GetWorldSettings(), C, Char);
			if (!H) { Fail(TEXT("hologram spawn failed")); return; }

			// The nearest old piece of the same kind.
			UClass* Kind = H->IsA(AFGConveyorBeltHologram::StaticClass()) ? AFGBuildableConveyorBelt::StaticClass()
				: H->IsA(AFGConveyorLiftHologram::StaticClass()) ? AFGBuildableConveyorLift::StaticClass()
				: H->IsA(AFGPipelineHologram::StaticClass()) ? AFGBuildablePipeline::StaticClass()
				: H->IsA(AFGResourceExtractorHologram::StaticClass()) ? AFGBuildableResourceExtractorBase::StaticClass() : nullptr;
			if (!Kind) { H->Destroy(); Fail(TEXT("only belts, lifts, pipes and Miners can be upgraded here")); return; }
			const FString F = LowerUnicode(NameFilter);
			AFGBuildable* Old = nullptr;
			double BestD = Radius * 100.0;
			for (TActorIterator<AFGBuildable> It(World, Kind); It; ++It)
			{
				if (!*It || !IsValid(*It)) continue;
				if (!F.IsEmpty() && !LowerUnicode((*It)->GetClass()->GetName()).Contains(F)) continue;
				const double D = FVector::Dist((*It)->GetActorLocation(), C);
				if (D <= BestD) { Old = *It; BestD = D; }
			}
			if (!Old) { H->Destroy(); Fail(TEXT("no piece of that kind within radius_m")); return; }
			Root->SetStringField(TEXT("old"), Old->GetClass()->GetName());
			if (Old->GetBuiltWithRecipe() == Recipe) { H->Destroy(); Root->SetBoolField(TEXT("already"), true); Fail(TEXT("it is already that one")); return; }

			auto Links = [](AActor* A) -> int32
			{
				int32 N = 0;
				TArray<UFGFactoryConnectionComponent*> Cs;
				if (A && IsValid(A)) A->GetComponents(Cs);
				for (UFGFactoryConnectionComponent* K : Cs) N += K && K->IsConnected() ? 1 : 0;
				return N;
			};
			const int32 LinksBefore = Links(Old);

			FVector Aim = Old->GetActorLocation(), Dir = FVector::UpVector;
			if (AFGBuildableConveyorBase* Conv = Cast<AFGBuildableConveyorBase>(Old))
			{
				Conv->GetLocationAndDirectionAtOffset(Conv->GetLength() * 0.5f, Aim, Dir);
			}
			FHitResult Hit = MakePointHit(Aim, Old, FVector::UpVector);
			Hit.TraceStart = Aim + FVector(0, 0, 300.0);
			Hit.TraceEnd = Aim - FVector(0, 0, 100.0);
			for (UActorComponent* K : Old->GetComponents())
			{
				if (UPrimitiveComponent* P = Cast<UPrimitiveComponent>(K)) { Hit.Component = P; break; }
			}
			if (!H->HasActorBegunPlay()) H->DispatchBeginPlay();
			for (int32 t = 0; t < 10; ++t)
			{
				H->UpdateHologramPlacement(Hit);
				H->ValidatePlacementAndCost(Inv);
				if (H->GetUpgradedActor() == Old && H->CanConstruct()) break;
				H->Tick(0.05f);
			}
			if (H->GetUpgradedActor() != Old)
			{
				H->Destroy();
				Fail(TEXT("the game doesn't offer this as an upgrade of that piece"));
				return;
			}

			const TArray<FItemAmount> Cost = H->GetCost(true);
			const bool bFree = FreeBuilds(World);
			TArray<TSharedPtr<FJsonValue>> Miss;
			TSharedRef<FJsonObject> CostJ = MakeShared<FJsonObject>();
			TMap<UClass*, int32> Before;
			for (const FItemAmount& A : Cost)
			{
				if (!A.ItemClass) continue;
				const int32 Have = Inv ? Inv->GetNumItems(A.ItemClass) : 0;
				Before.Add(A.ItemClass, Have);
				CostJ->SetNumberField(ItemName(A.ItemClass), A.Amount);
				if (bFree || Have >= A.Amount) continue;
				TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
				J->SetStringField(TEXT("item"), ItemName(A.ItemClass));
				J->SetNumberField(TEXT("need"), A.Amount);
				J->SetNumberField(TEXT("have"), Have);
				Miss.Add(MakeShared<FJsonValueObject>(J));
			}
			Root->SetObjectField(TEXT("cost"), CostJ);
			if (Miss.Num() > 0)
			{
				H->Destroy();
				Root->SetArrayField(TEXT("missing"), Miss);
				Fail(TEXT("not enough materials"));
				return;
			}
			// Same shape in the same place, so a soft warning (clearance) is nothing new; hard refusals still count.
			TArray<TSubclassOf<UFGConstructDisqualifier>> Dq;
			H->GetConstructDisqualifiers(Dq);
			bool bOk = true;
			for (TSubclassOf<UFGConstructDisqualifier> D : Dq)
			{
				bOk &= D && (UFGConstructDisqualifier::GetIsSoftDisqualifier(D) || LowerUnicode(D->GetName()).Contains(TEXT("initializing")));
			}
			if (!Dq.IsEmpty()) Root->SetStringField(TEXT("reasons"), HoloDisqualifierText(H));
			// What the old piece is joined to, and which end of the new one takes each over: a lift's end 0 is its foot
			// (the hologram keeps its top end's component down there too, so its place says nothing); a belt's by place.
			struct FEnd { FVector At; UFGFactoryConnectionComponent* Old; UFGFactoryConnectionComponent* Peer; int32 Slot; };
			TArray<FEnd> Ends;
			FObjectProperty* SnapP = FindFProperty<FObjectProperty>(H->GetClass(), TEXT("mSnappedConnectionComponents"));
			FObjectProperty* OwnP = FindFProperty<FObjectProperty>(H->GetClass(), TEXT("mConnectionComponents"));
			const bool bConv = Old->IsA(AFGBuildableConveyorBase::StaticClass());
			bool bEndsReady = !bConv || (SnapP && OwnP && SnapP->ArrayDim == 2 && OwnP->ArrayDim == 2);
			{
				TArray<UFGFactoryConnectionComponent*> Cs;
				Old->GetComponents(Cs);
				int32 Used = 0;
				for (UFGFactoryConnectionComponent* K : Cs)
				{
					if (!K || !K->IsConnected() || !K->GetConnection()) continue;
					FEnd E{K->GetComponentLocation(), K, K->GetConnection(), -1};
					if (bConv && bEndsReady)
					{
						if (Old->IsA(AFGBuildableConveyorLift::StaticClass()))
						{
							E.Slot = FVector::Dist(E.At, Old->GetActorLocation()) < 100.0 ? 0 : 1;
						}
						else
						{
							double Near2 = 100.0 * 100.0;
							for (int32 i = 0; i < 2; ++i)
							{
								USceneComponent* Own = Cast<USceneComponent>(OwnP->GetObjectPropertyValue(OwnP->ContainerPtrToValuePtr<void>(H, i)));
								const double D = Own ? FVector::DistSquared(Own->GetComponentLocation(), E.At) : 1e18;
								if (D < Near2) { Near2 = D; E.Slot = i; }
							}
						}
						if (E.Slot < 0 || (Used & (1 << E.Slot))) bEndsReady = false;
						else Used |= 1 << E.Slot;
					}
					Ends.Add(E);
				}
			}
			Root->SetBoolField(TEXT("endsReady"), bEndsReady);
			if (!bEndsReady)
			{
				H->Destroy();
				Fail(TEXT("can't tell which end of the new piece takes over which connection; nothing was changed"));
				return;
			}
			if (bDry || !bOk)
			{
				H->Destroy();
				Root->SetBoolField(TEXT("dryRun"), bDry);
				Root->SetBoolField(TEXT("valid"), bOk);
				if (!bOk) { Fail(TEXT("the game refuses this upgrade")); return; }
				Result = FinishJson(Root);
				return;
			}
			H->ResetConstructDisqualifiers();
			H->SetPlacementMaterialState(EHologramMaterialState::HMS_OK);

			if (UFunction* Fn = Old->FindFunction(FName(TEXT("PreUpgrade")))) Old->ProcessEvent(Fn, nullptr);
			// Dec 31: the first try built the better belt with both ends unconnected (the old belt still held its
			// neighbours). So free the neighbours and hand them to the hologram as its snapped ends: the game's own
			// Construct then joins them before the belt reaches the belt subsystem (as build_belt does).
			for (const FEnd& E : Ends)
			{
				if (E.Slot >= 0) SnapP->SetObjectPropertyValue(SnapP->ContainerPtrToValuePtr<void>(H, E.Slot), E.Peer);
			}
			for (const FEnd& E : Ends) E.Old->ClearConnection();
			FNetConstructionID NetID;
			if (AFGBuildableSubsystem* Sub = AFGBuildableSubsystem::Get(H)) NetID = Sub->GetNewNetConstructionID();
			TArray<AActor*> Kids;
			AFGBuildableHologram* BH = Cast<AFGBuildableHologram>(H);
			AActor* New = BH ? BH->Construct(Kids, NetID) : H->Construct(Kids, NetID);
			H->Destroy();
			if (!New || !IsValid(New) || New == Old)
			{
				for (const FEnd& E : Ends) if (!E.Old->IsConnected() && !E.Peer->IsConnected()) E.Old->SetConnection(E.Peer);
				Fail(TEXT("nothing was built; the old piece still stands"));
				return;
			}
			Root->SetNumberField(TEXT("connectionsBuilt"), Links(New));

			// Hand over what's on it.
			if (UFunction* Fn = Old->FindFunction(FName(TEXT("Upgrade"))))
			{
				TArray<uint8> Buf;
				Buf.SetNumZeroed(FMath::Max<int32>(Fn->ParmsSize, 1));
				for (TFieldIterator<FProperty> It(Fn); It && It->HasAnyPropertyFlags(CPF_Parm); ++It)
				{
					if (FObjectPropertyBase* OP = CastField<FObjectPropertyBase>(*It)) OP->SetObjectPropertyValue_InContainer(Buf.GetData(), New);
				}
				Old->ProcessEvent(Fn, Buf.GetData());
			}
			// The old one's price back, as the build gun does.
			TArray<FInventoryStack> Refund;
			if (UFunction* RF = Old->FindFunction(FName(TEXT("GetDismantleRefund"))))
			{
				TArray<uint8> Buf;
				Buf.SetNumZeroed(FMath::Max<int32>(RF->ParmsSize, 1));
				for (TFieldIterator<FProperty> It(RF); It && It->HasAnyPropertyFlags(CPF_Parm); ++It) It->InitializeValue_InContainer(Buf.GetData());
				FArrayProperty* OutP = nullptr;
				for (TFieldIterator<FProperty> It(RF); It && It->HasAnyPropertyFlags(CPF_Parm); ++It)
				{
					if (FArrayProperty* AP = CastField<FArrayProperty>(*It)) OutP = AP;
					else if (FBoolProperty* BP = CastField<FBoolProperty>(*It)) BP->SetPropertyValue_InContainer(Buf.GetData(), bFree);
				}
				if (OutP)
				{
					Old->ProcessEvent(RF, Buf.GetData());
					Refund = *OutP->ContainerPtrToValuePtr<TArray<FInventoryStack>>(Buf.GetData());
				}
				for (TFieldIterator<FProperty> It(RF); It && It->HasAnyPropertyFlags(CPF_Parm); ++It) It->DestroyValue_InContainer(Buf.GetData());
			}
			if (UFunction* Fn = Old->FindFunction(FName(TEXT("Dismantle")))) Old->ProcessEvent(Fn, nullptr);
			if (IsValid(Old)) Old->K2_DestroyActor();
			// An end still loose at a machine, splitter, merger or box: join it. Never belt to belt here (joining
			// belts after they are built crashed the factory tick on Dec 29).
			{
				TArray<UFGFactoryConnectionComponent*> Cs;
				New->GetComponents(Cs);
				for (const FEnd& E : Ends)
				{
					if (E.Peer->IsConnected() || Cast<AFGBuildableConveyorBase>(E.Peer->GetOuterBuildable())) continue;
					for (UFGFactoryConnectionComponent* K : Cs)
					{
						if (!K || K->IsConnected() || FVector::Dist(K->GetComponentLocation(), E.At) > 50.0) continue;
						if (K->GetDirection() == E.Peer->GetDirection()) continue;
						K->SetConnection(E.Peer);
						Root->SetBoolField(TEXT("joinedAfter"), true);
						break;
					}
				}
			}

			if (Inv && !bFree)
			{
				for (const FItemAmount& A : Cost)
				{
					if (!A.ItemClass) continue;
					const int32 Removed = Before[A.ItemClass] - Inv->GetNumItems(A.ItemClass);
					if (Removed < A.Amount) Inv->Remove(A.ItemClass, A.Amount - Removed);
				}
			}
			TSharedRef<FJsonObject> RefJ = MakeShared<FJsonObject>();
			TArray<FInventoryStack> Spill;
			for (const FInventoryStack& S : Refund)
			{
				if (S.NumItems <= 0 || !S.Item.GetItemClass() || !Inv) continue;
				const int32 Added = Inv->AddStack(S, true);
				RefJ->SetNumberField(ItemName(S.Item.GetItemClass()), Added);
				if (Added < S.NumItems) { FInventoryStack R = S; R.NumItems = S.NumItems - Added; Spill.Add(R); }
			}
			int32 SpillN = 0;
			for (const FInventoryStack& S : Spill) SpillN += S.NumItems;
			if (SpillN) Root->SetNumberField(TEXT("refundLost"), SpillN);
			const FVector L = New->GetActorLocation() / 100.0;
			Root->SetStringField(TEXT("built"), New->GetClass()->GetName());
			Root->SetNumberField(TEXT("x"), L.X);
			Root->SetNumberField(TEXT("y"), L.Y);
			Root->SetNumberField(TEXT("z"), L.Z);
			Root->SetObjectField(TEXT("refunded"), RefJ);
			Root->SetNumberField(TEXT("connectionsBefore"), LinksBefore);
			Root->SetNumberField(TEXT("connectionsAfter"), Links(New));
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolConveyorNetwork(const TSharedPtr<FJsonObject>& Args)
	{
		bool bShape = false;
		Args->TryGetBoolField(TEXT("shape"), bShape);
		// Dec 31, Steve: "upgrade all belts to their most efficient speed". Read-only: every building with a belt port,
		// what it makes and takes a minute at its clock, and every belt run between two of them, piece by piece.
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, bShape, &Result]()
		{
			TMap<AFGBuildable*, int32> Ids;
			TArray<AFGBuildable*> List;
			for (TActorIterator<AFGBuildable> It(World); It; ++It)
			{
				AFGBuildable* B = *It;
				if (!B || !IsValid(B) || B->IsA(AFGBuildableConveyorBase::StaticClass())) continue;
				if (!B->FindComponentByClass<UFGFactoryConnectionComponent>()) continue;
				Ids.Add(B, List.Num());
				List.Add(B);
			}
			auto Put = [](TSharedRef<FJsonObject> J, AActor* A)
			{
				const FVector L = A->GetActorLocation();
				J->SetStringField(TEXT("class"), A->GetClass()->GetName());
				J->SetNumberField(TEXT("x"), FMath::RoundToDouble(L.X) / 100.0);
				J->SetNumberField(TEXT("y"), FMath::RoundToDouble(L.Y) / 100.0);
				J->SetNumberField(TEXT("z"), FMath::RoundToDouble(L.Z) / 100.0);
			};
			TArray<TSharedPtr<FJsonValue>> Nodes, Links;
			for (int32 Id = 0; Id < List.Num(); ++Id)
			{
				AFGBuildable* B = List[Id];
				TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
				Put(J, B);
				TSharedRef<FJsonObject> Makes = MakeShared<FJsonObject>(), Takes = MakeShared<FJsonObject>();
				if (AFGBuildableFactory* M = Cast<AFGBuildableFactory>(B))
				{
					J->SetNumberField(TEXT("clock"), M->GetPendingPotential());
					if (M->IsProductionPaused()) J->SetBoolField(TEXT("paused"), true);
				}
				if (AFGBuildableManufacturer* Manu = Cast<AFGBuildableManufacturer>(B))
				{
					TSubclassOf<UFGRecipe> R = Manu->GetCurrentRecipe();
					const UFGRecipe* CDO = R ? R.GetDefaultObject() : nullptr;
					const double Dur = CDO ? CDO->GetManufacturingDuration() : 0.0;
					if (CDO && Dur > 0.0)
					{
						const double PerMin = 60.0 / Dur * Manu->GetPendingPotential();
						for (const FItemAmount& A : CDO->GetProducts()) Makes->SetNumberField(ItemName(A.ItemClass), A.Amount * PerMin);
						for (const FItemAmount& A : CDO->GetIngredients()) Takes->SetNumberField(ItemName(A.ItemClass), A.Amount * PerMin);
					}
				}
				else if (AFGBuildableResourceExtractor* Ex = Cast<AFGBuildableResourceExtractor>(B))
				{
					Makes->SetNumberField(TEXT("ore"), Ex->GetExtractionPerMinute());
				}
				else if (AFGBuildableStorage* Store = Cast<AFGBuildableStorage>(B))
				{
					J->SetBoolField(TEXT("storage"), true);
					if (UFGInventoryComponent* Inv = Store->GetStorageInventory())
					{
						TArray<FInventoryStack> Stacks;
						Inv->GetInventoryStacks(Stacks);
						for (const FInventoryStack& S : Stacks)
							if (S.HasItems()) Makes->SetNumberField(ItemName(S.Item.GetItemClass()), 0);
					}
				}
				J->SetObjectField(TEXT("makes"), Makes);
				J->SetObjectField(TEXT("takes"), Takes);
				Nodes.Add(MakeShared<FJsonValueObject>(J));

				TArray<UFGFactoryConnectionComponent*> Cs;
				B->GetComponents(Cs);
				for (UFGFactoryConnectionComponent* C : Cs)
				{
					if (!C || C->GetDirection() != EFactoryConnectionDirection::FCD_OUTPUT || !C->IsConnected()) continue;
					TArray<TSharedPtr<FJsonValue>> Pieces;
					UFGFactoryConnectionComponent* P = C->GetConnection();
					while (P && Pieces.Num() < 2000)
					{
						AFGBuildableConveyorBase* CB = Cast<AFGBuildableConveyorBase>(P->GetOuterBuildable());
						if (!CB) break;
						TSharedRef<FJsonObject> PJ = MakeShared<FJsonObject>();
						Put(PJ, CB);
						AFGBuildableConveyorBelt* AsBelt = Cast<AFGBuildableConveyorBelt>(CB);
						if (USplineComponent* Sp = bShape && AsBelt ? AsBelt->GetSplineComponent() : nullptr)
						{
							TArray<TSharedPtr<FJsonValue>> Pts;
							const float Len = Sp->GetSplineLength();
							const int32 Steps = FMath::Max(1, FMath::CeilToInt(Len / 50.0f));
							for (int32 i = 0; i <= Steps; ++i)
							{
								const FVector V = Sp->GetLocationAtDistanceAlongSpline(Len * i / Steps, ESplineCoordinateSpace::World);
								TArray<TSharedPtr<FJsonValue>> Pt;
								for (double Q : { V.X, V.Y, V.Z }) Pt.Add(MakeShared<FJsonValueNumber>(FMath::RoundToDouble(Q) / 100.0));
								Pts.Add(MakeShared<FJsonValueArray>(Pt));
							}
							PJ->SetArrayField(TEXT("points"), Pts);
						}
						Pieces.Add(MakeShared<FJsonValueObject>(PJ));
						UFGFactoryConnectionComponent* Far = (P == CB->GetConnection0()) ? CB->GetConnection1() : CB->GetConnection0();
						P = Far ? Far->GetConnection() : nullptr;
					}
					if (Pieces.IsEmpty()) continue;
					const int32* To = P ? Ids.Find(P->GetOuterBuildable()) : nullptr;
					TSharedRef<FJsonObject> LJ = MakeShared<FJsonObject>();
					LJ->SetNumberField(TEXT("from"), Id);
					LJ->SetNumberField(TEXT("to"), To ? *To : -1);
					LJ->SetArrayField(TEXT("pieces"), Pieces);
					Links.Add(MakeShared<FJsonValueObject>(LJ));
				}
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetArrayField(TEXT("nodes"), Nodes);
			Root->SetArrayField(TEXT("links"), Links);
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolResourceNode(const TSharedPtr<FJsonObject>& Args)
	{
		double X = 0, Y = 0, R = 40;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y))
		{
			return {true, TEXT("{\"error\":\"x,y required\"}")};
		}
		Args->TryGetNumberField(TEXT("radius_m"), R);
		bool bClear = false, bProbe = false, bFix = false;
		int32 FixStep = 4;
		Args->TryGetBoolField(TEXT("clear_occupied"), bClear);
		// probe_miner removed for release: the hologram probe loop AV-crashes the game.
		Args->TryGetBoolField(TEXT("fix_miner"), bFix);
		Args->TryGetNumberField(TEXT("step"), FixStep);

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, X, Y, R, bClear, bProbe, bFix, FixStep, &Result]()
		{
			const FVector Center(X * 100.0, Y * 100.0, -4500.0);
			AFGResourceNodeBase* N = nullptr;
			double BestD = 1e9;
			for (TActorIterator<AFGResourceNodeBase> It(World); It; ++It)
			{
				AFGResourceNodeBase* C = *It;
				if (!C || !IsValid(C)) continue;
				const double D = FVector::DistSquared(C->GetActorLocation(), Center);
				if (D < BestD) { BestD = D; N = C; }
			}
			if (!N || BestD > (R * 100.0) * (R * 100.0))
			{
				Result = FString::Printf(TEXT("{\"error\":\"no resource node within %.0f m\"}"), R);
				return;
			}
			bool bOcc = false;
			UE_LOG(LogTemp, Warning, TEXT("MCPFIX p1 node=%s"), *GetNameSafe(N));
			for (TFieldIterator<FBoolProperty> Bit(N->GetClass()); Bit; ++Bit)
			{
				if (FCString::Stricmp(*Bit->GetName(), TEXT("mIsOccupied")) == 0)
				{
					bOcc = Bit->GetPropertyValue_InContainer(N);
					if (bClear && bOcc)
					{
						const bool bFalse = false;
						Bit->SetPropertyValue_InContainer(N, bFalse);
						bOcc = false;
					}
					break;
				}
			}
			FString FixInfo = TEXT("null");
			if (bFix)
			{
				AFGBuildableResourceExtractorBase* Miner = nullptr;
				double MD = 1e9;
				for (TActorIterator<AFGBuildableResourceExtractorBase> It(World); It; ++It)
				{
					AFGBuildableResourceExtractorBase* M = *It;
					if (!M || !IsValid(M)) continue;
					const double D = FVector::DistSquared(M->GetActorLocation(), N->GetActorLocation());
					if (D < MD) { MD = D; Miner = M; }
				}
				UE_LOG(LogTemp, Warning, TEXT("MCPFIX p2 miner=%s md=%.0f"), *GetNameSafe(Miner), MD);
				if (!Miner || MD > 2500.0 * 2500.0)
				{
					FixInfo = TEXT("{\"error\":\"no extractor within 25 m\"}");
				}
				else
				{
					// Property-offset experiments failed (FindFProperty reads vtable-region garbage
					// on this runtime build; writing through it would corrupt memory). Use the
					// vanilla claim path only: SetResourceNode takes a plain AFGResourceNode*
					// (no interface types anywhere) and does assign + claim + OnExtractableResourceSet.
					AFGResourceNode* RN = Cast<AFGResourceNode>(N);
					if (!RN)
					{
						FixInfo = FString::Printf(TEXT("{\"error\":\"node %s is not AFGResourceNode\"}"), *GetNameSafe(N->GetClass()));
					}
					else
					{
						// step 5 = read-only diagnostic: dump every object property whose name
						// mentions Extract/Resource with owner class, offset and raw pointer.
						// No dereference anywhere (garbage pointers must never be touched).
						if (FixStep == 5)
						{
							FString Dump = TEXT("[");
							bool bFirst = true;
							for (TFieldIterator<FProperty> P(Miner->GetClass(), EFieldIteratorFlags::IncludeSuper); P; ++P)
							{
								FProperty* Prop = *P;
								FObjectProperty* OP2 = CastField<FObjectProperty>(Prop);
								if (!OP2) continue;
								FString PN = Prop->GetName();
								if (!PN.Contains(TEXT("Extract")) && !PN.Contains(TEXT("Resource"))) continue;
								UObject* Raw = OP2->GetObjectPropertyValue(Miner);
								if (!bFirst) Dump += TEXT(",");
								bFirst = false;
								Dump += FString::Printf(TEXT("{\"name\":\"%s\",\"owner\":\"%s\",\"off\":%u,\"raw\":\"%p\"}"),
									*PN, *GetNameSafe(Prop->GetOwnerClass()), Prop->GetOffset_ForInternal(), Raw);
							}
							Dump += TEXT("]");
							UE_LOG(LogTemp, Warning, TEXT("MCPFIX step5 dump: %s"), *Dump);
							FixInfo = Dump;
						}
						else
						{
							// NEVER call N->SetIsOccupied() on BP_ResourceDeposit_C: it AV-crashes
							// the game (verified twice). SetResourceNode claims the node internally.
							Miner->SetResourceNode(RN);
							UE_LOG(LogTemp, Warning, TEXT("MCPFIX p6 SetResourceNode done"));
						FixInfo = FString::Printf(TEXT("{\"miner\":\"%s\",\"step\":%d,\"at\":{\"x\":%.1f,\"y\":%.1f},\"claimed\":true}"),
							*GetNameSafe(Miner->GetClass()), FixStep,
							Miner->GetActorLocation().X / 100.0, Miner->GetActorLocation().Y / 100.0);
						}
					}
				}
			}
			FString SnapInfo = TEXT("null");
			FString Dqs = TEXT("\"\"");
			FString HoloAt = TEXT("{}");
			if (bProbe)
			{
				TSubclassOf<UFGRecipe> Recipe = nullptr;
				FString ProductName;
				TArray<FString> Near;
				if (!ResolveBuildRecipe(TEXT("Miner"), Recipe, ProductName, Near))
				{
					Result = FString::Printf(TEXT("{\"error\":\"miner recipe not found\",\"occupied\":%s}"), bOcc ? TEXT("true") : TEXT("false"));
					return;
				}
				APlayerController* PC = World->GetFirstPlayerController();
				AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
				AFGHologram* H = AFGHologram::SpawnHologramFromRecipe(Recipe, Char ? (AActor*)Char : (AActor*)World->GetWorldSettings(), N->GetActorLocation(), Char);
				if (H)
				{
					FVector NodeLoc = N->GetActorLocation();
					FHitResult NodeHit;
					bool bReal = false;
					const FVector NUp = NodeLoc + FVector(0, 0, 2000.0);
					const FVector NDn = NodeLoc - FVector(0, 0, 3000.0);
					FCollisionQueryParams NP(FName(TEXT("McpNodeTrace2")));
					for (ECollisionChannel Ch : { ECC_Visibility, ECC_WorldStatic, ECC_GameTraceChannel1 })
					{
						if (World->LineTraceSingleByChannel(NodeHit, NUp, NDn, Ch, NP) && NodeHit.GetActor() == N)
						{
							bReal = true;
							break;
						}
					}
					if (!bReal)
					{
						NodeLoc.Z += 150.0;
						NodeHit = MakePointHit(NodeLoc, N, FVector::UpVector);
						TArray<UActorComponent*> Comps;
						N->GetComponents(Comps);
						for (UActorComponent* C : Comps)
						{
							if (UPrimitiveComponent* P = Cast<UPrimitiveComponent>(C)) { NodeHit.Component = P; break; }
						}
					}
					H->PreHologramPlacement(NodeHit, false);
					const bool bSnap = H->TrySnapToActor(NodeHit);
					H->SetHologramLocationAndRotation(NodeHit);
					H->UpdateHologramPlacement(NodeHit);
					H->UpdateHologramPlacement(NodeHit);
					if (!H->HasActorBegunPlay()) { H->DispatchBeginPlay(); }
					APlayerController* PC2 = World->GetFirstPlayerController();
					AFGCharacterPlayer* Char2 = PC2 ? Cast<AFGCharacterPlayer>(PC2->GetPawn()) : nullptr;
					UFGInventoryComponent* Inv2 = Char2 ? Char2->GetInventory() : nullptr;
					for (int32 t = 0; t < 30; ++t) { H->Tick(0.05f); }
					H->ValidatePlacementAndCost(Inv2);
					UObject* SnapObj = nullptr;
					for (TFieldIterator<FInterfaceProperty> Iit(H->GetClass()); Iit; ++Iit)
					{
						if (FCString::Stricmp(*Iit->GetName(), TEXT("mSnappedExtractableResource")) == 0)
						{
							const FScriptInterface* SI = Iit->GetPropertyValuePtr(H);
							if (SI) { SnapObj = SI->GetObject(); }
							break;
						}
					}
					const FVector HL = H->GetActorLocation();
					SnapInfo = FString::Printf(TEXT("{\"snapRet\":%s,\"realHit\":%s,\"obj\":\"%s\"}"),
						bSnap ? TEXT("true") : TEXT("false"), bReal ? TEXT("true") : TEXT("false"),
						SnapObj ? *SnapObj->GetClass()->GetName() : TEXT("NULL"));
					Dqs = FString(TEXT("\"")) + HoloDisqualifierText(H) + FString(TEXT("\""));
					HoloAt = FString::Printf(TEXT("{\"x\":%.1f,\"y\":%.1f,\"z\":%.1f}"), HL.X / 100.0, HL.Y / 100.0, HL.Z / 100.0);
					H->Destroy();
				}
				else
				{
					SnapInfo = TEXT("{\"error\":\"hologram spawn failed\"}");
				}
			}
			const FVector NL = N->GetActorLocation();
			Result = FString::Printf(TEXT("{\"node\":\"%s\",\"at\":{\"x\":%.1f,\"y\":%.1f,\"z\":%.1f},\"occupied\":%s,\"fix\":%s,\"snapped\":%s,\"disqualifiers\":%s,\"holoAt\":%s}"),
				*GetNameSafe(N->GetClass()), NL.X / 100.0, NL.Y / 100.0, NL.Z / 100.0,
				bOcc ? TEXT("true") : TEXT("false"), *FixInfo, *SnapInfo, *Dqs, *HoloAt);
		});
		return {false, Result};
	}

	UFGFactoryConnectionComponent* FindConnectorNear(UWorld* World, const FVector& P, double RadiusUU, bool bWantOutput, FString& OutInfo);

	FMcpToolResult ToolBuild(const TSharedPtr<FJsonObject>& Args)
	{
		FString Query;
		if (!Args->TryGetStringField(TEXT("query"), Query) || Query.IsEmpty())
		{
			return {true, TEXT("{\"error\":\"query (product display name or class, e.g. 'Smelter' / 'Foundation') required\"}")};
		}
		double X = 0, Y = 0, Z = 0, Yaw = 0;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y) || !Args->TryGetNumberField(TEXT("z"), Z))
		{
			return {true, TEXT("{\"error\":\"arguments x,y,z (meters) required\"}")};
		}
		const bool bYawGiven = Args->TryGetNumberField(TEXT("yaw"), Yaw);
		double FlatZ = 0;
		const bool bFlat = Args->TryGetNumberField(TEXT("flat_z"), FlatZ);
		double TopZ = 0;  // conveyor lifts: the height click (meters, absolute)
		const bool bTop = Args->TryGetNumberField(TEXT("top_z"), TopZ);
		double TopTurn = 0;  // conveyor lifts: turn the top opening (degrees), like scrolling at the height step
		const bool bTurn = Args->TryGetNumberField(TEXT("top_turn"), TopTurn);
		bool bSnapArg = true;  // snap:false places a splitter/merger on the floor instead of onto the nearest belt
		Args->TryGetBoolField(TEXT("snap"), bSnapArg);
		const bool bSnapToBelt = bSnapArg;
		// at_z: aim from just above z (a floor of a tower), not from 30 m up (that hit the floor above, or a tree).
		bool bAtZArg = false;
		const bool bAtZ = Args->TryGetBoolField(TEXT("at_z"), bAtZArg) && bAtZArg;
		bool DryRun = false;
		const bool bDry = Args->TryGetBoolField(TEXT("dry_run"), DryRun) && DryRun;
		// grid: snap x,y to world-grid cell centers (cell size g, centers at k*g + g/2,
		// which is exactly how the game's 8m foundation grid sits around world origin).
		double Grid = 0;
		Args->TryGetNumberField(TEXT("grid"), Grid);
		if (Grid > 0.0)
		{
			const double G = Grid * 100.0;
			X = (FMath::FloorToDouble(X * 100.0 / G) * G + G * 0.5) / 100.0;
			Y = (FMath::FloorToDouble(Y * 100.0 / G) * G + G * 0.5) / 100.0;
		}

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, &Query, X, Y, Z, Yaw, bYawGiven, bFlat, FlatZ, bTop, TopZ, bTurn, TopTurn, bSnapToBelt, bAtZ, bDry, DryRun, &Result]()
		{
			TSubclassOf<UFGRecipe> Recipe = nullptr;
			FString ProductName;
			TArray<FString> Near;
			if (!ResolveBuildRecipe(Query, Recipe, ProductName, Near))
			{
				FString List;
				for (const FString& N : Near) { List += N + TEXT("; "); }
				Result = FString::Printf(TEXT("{\"error\":\"no buildable recipe matched\",\"nearMatches\":[\"%s\"]}"), *List);
				return;
			}
			{
				const FString Block = FairPlayBlock(World, Recipe, ProductName);
				if (!Block.IsEmpty()) { Result = Block; return; }
			}

			APlayerController* PC = World->GetFirstPlayerController();
			AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
			const FVector Target(X * 100.0, Y * 100.0, Z * 100.0);

			AFGHologram* H = AFGHologram::SpawnHologramFromRecipe(Recipe, Char ? (AActor*)Char : (AActor*)World->GetWorldSettings(), Target, Char);
			if (!H)
			{
				Result = FString::Printf(TEXT("{\"error\":\"recipe %s has no hologram or spawn failed\"}"), *Recipe->GetName());
				return;
			}

			// Extractor holograms must snap onto a real resource-node actor: the vanilla
			// build gun hits the node's collider; a plain ground trace fails NeedsResourceNode.
			if (H->IsA(AFGResourceExtractorHologram::StaticClass()))
			{
				AFGResourceNodeBase* BestNode = nullptr;
				double BestD = 1e9;
				for (TObjectIterator<AFGResourceNodeBase> It; It; ++It)
				{
					AFGResourceNodeBase* N = *It;
					if (!N || !IsValid(N) || N->IsValidLowLevelFast(true) == false) continue;
					if (!N || !IsValid(N)) continue;
					const double D = FVector::DistSquared(N->GetActorLocation(), Target);
					if (D < BestD) { BestD = D; BestNode = N; }
				}
				if (BestNode && BestD < 12000.0 * 12000.0) // within 120 m
				{
					FVector NodeLoc = BestNode->GetActorLocation();
					FHitResult NodeHit;
					bool bRealNodeHit = false;
					// Real trace onto the deposit mesh (like the player's aim ray).
					const FVector NUp = NodeLoc + FVector(0, 0, 2000.0);
					const FVector NDn = NodeLoc - FVector(0, 0, 3000.0);
					FCollisionQueryParams NP(FName(TEXT("McpNodeTrace")));
					for (ECollisionChannel Ch : { ECC_Visibility, ECC_WorldStatic, ECC_GameTraceChannel1 })
					{
						if (World->LineTraceSingleByChannel(NodeHit, NUp, NDn, Ch, NP) && NodeHit.GetActor() == BestNode)
						{
							bRealNodeHit = true;
							break;
						}
					}
					if (!bRealNodeHit)
					{
						NodeLoc.Z += 150.0;
						NodeHit = MakePointHit(NodeLoc, BestNode, FVector::UpVector);
						TArray<UActorComponent*> Comps;
						BestNode->GetComponents(Comps);
						for (UActorComponent* C : Comps)
						{
							if (UPrimitiveComponent* P = Cast<UPrimitiveComponent>(C)) { NodeHit.Component = P; break; }
						}
					}
					H->PreHologramPlacement(NodeHit, false);
					const bool bSnap = H->TrySnapToActor(NodeHit);
					H->SetHologramLocationAndRotation(NodeHit);
					H->UpdateHologramPlacement(NodeHit);
					H->UpdateHologramPlacement(NodeHit);
					// A miner turns on its node like the rest of the line (its output must face the next machine).
					if (bYawGiven)
					{
						const int32 MinerYawDiff = FMath::RoundToInt(FMath::UnwindDegrees(Yaw - H->GetActorRotation().Yaw));
						if (MinerYawDiff != 0) H->ScrollRotate(MinerYawDiff, 1);
						if (FMath::Abs(FMath::UnwindDegrees(Yaw - H->GetActorRotation().Yaw)) > 1.0)
						{
							// Keep the node's tilt: a level miner on a sloped node is "Surface is too uneven!".
							const FRotator Cur = H->GetActorRotation();
							H->SetActorRotation(FRotator(Cur.Pitch, Yaw, Cur.Roll));
						}
					}
					const FVector HL = H->GetActorLocation();
					Result = FinishHoloBuild(H, World, TEXT("build"), bDry);
					if (Result.StartsWith(TEXT("{\"built\"")))
					{
						Result = Result.Left(Result.Len() - 1) + FString::Printf(TEXT(",\"product\":\"%s\",\"nodeSnap\":true}"), *ProductName);
					}
					else if (Result.StartsWith(TEXT("{\"error\"")))
					{
						Result = Result.Left(Result.Len() - 1) + FString::Printf(TEXT(",\"nodeSnap\":false,\"snapRet\":%s,\"realHit\":%s,\"node\":\"%s\",\"nodeAt\":{\"x\":%.1f,\"y\":%.1f,\"z\":%.1f},\"holoAt\":{\"x\":%.1f,\"y\":%.1f,\"z\":%.1f}}"),
							bSnap ? TEXT("true") : TEXT("false"), bRealNodeHit ? TEXT("true") : TEXT("false"), *BestNode->GetClass()->GetName(),
							BestNode->GetActorLocation().X / 100.0, BestNode->GetActorLocation().Y / 100.0, BestNode->GetActorLocation().Z / 100.0,
							HL.X / 100.0, HL.Y / 100.0, HL.Z / 100.0);
					}
					return;
				}
			}

			// Prefer a REAL engine trace hit (like the build gun's aim raycast): some
			// blueprint-side init logic only completes when it sees a fully populated
			// FHitResult (component, physics object, sweep data). Fall back to synthetic.
			FHitResult PlaceHit;
			const FVector TraceStart = Target + FVector(0, 0, bAtZ ? 300.0 : 3000.0);
			const FVector TraceEnd = Target - FVector(0, 0, 5000.0);
			FCollisionQueryParams Params(FName(TEXT("McpBuildTrace")));
			bool bRealHit = false;
			for (ECollisionChannel Ch : { ECC_Visibility, ECC_WorldStatic, ECC_GameTraceChannel1 })
			{
				// at_z (a floor of a tower): aim past machines, lifts and poles to the floor itself (a floor's
				// foundations are lightweight instances, not buildable actors), as a machine one floor down
				// gave "Invalid aim location" to the tile above it.
				for (int32 Skip = 0; Skip < 12; ++Skip)
				{
					if (!World->LineTraceSingleByChannel(PlaceHit, TraceStart, TraceEnd, Ch, Params)) break;
					if (bAtZ && PlaceHit.GetActor() && PlaceHit.GetActor()->IsA(AFGBuildable::StaticClass()))
					{
						Params.AddIgnoredActor(PlaceHit.GetActor());
						continue;
					}
					bRealHit = true;
					break;
				}
				if (bRealHit) break;
			}

			// A conveyor lift asked for at a free belt end or port: aim at that connector, like the build gun
			// snapping a lift onto a belt end. The lift then needs no floor, and a lift hung from an output
			// flows down (Steve, Dec 29: screws carried down the cliff to the Rotor Assembler).
			UFGFactoryConnectionComponent* LiftSnap = nullptr;
			if (H->IsA(AFGConveyorLiftHologram::StaticClass()) && bSnapToBelt)
			{
				FString SnapInfo;
				for (bool bOut : { true, false })
				{
					UFGFactoryConnectionComponent* C = FindConnectorNear(World, Target, 150.0, bOut, SnapInfo);
					if (C && !C->IsConnected() && (!LiftSnap || FVector::Dist(C->GetComponentLocation(), Target) < FVector::Dist(LiftSnap->GetComponentLocation(), Target)))
					{
						LiftSnap = C;
					}
				}
			}

			// One placement pass: game code does snapping, grid alignment and ground adjust.
			if (LiftSnap)
			{
				H->UpdateHologramPlacement(MakePointHit(LiftSnap->GetComponentLocation(), LiftSnap->GetOuterBuildable(), LiftSnap->GetForwardVector()));
			}
			else if (bRealHit)
			{
				H->UpdateHologramPlacement(PlaceHit);
			}
			else
			{
				H->UpdateHologramPlacement(MakePointHit(Target, nullptr, FVector::UpVector));
			}

			// Apply the requested yaw through the build gun's own rotation input.
			const float CurYaw = H->GetActorRotation().Yaw;
			const int32 YawDiff = FMath::RoundToInt(FMath::UnwindDegrees(Yaw - CurYaw));
			if (YawDiff != 0)
			{
				H->ScrollRotate(YawDiff, 1);
			}

			// flat_z: force the hologram onto one absolute plane (level floors regardless of terrain).
			if (bFlat)
			{
				const FVector FlatLoc(Target.X, Target.Y, FlatZ * 100.0);
				H->SetHologramLocationAndRotation(MakePointHit(FlatLoc, nullptr, FVector::UpVector));
				H->SetActorLocation(FlatLoc);
			}

			// After flat_z too: some holograms ignore scroll input here (the playtest saw machines built at yaw 0 when asked for 90):
			// set the rotation directly so the piece really faces the asked way.
			if (bYawGiven && FMath::Abs(FMath::UnwindDegrees(Yaw - H->GetActorRotation().Yaw)) > 1.0)
			{
				const FRotator Cur = H->GetActorRotation();  // keep the tilt the placement gave it
				H->SetActorRotation(FRotator(Cur.Pitch, Yaw, Cur.Roll));
			}

			// Conveyor lift: the build gun's second step sets the height. Click the base, then aim at the top
			// height and click again (pumping ticks like build_belt so the step can finish synchronously).
			FString LiftNote;
			if (AFGConveyorLiftHologram* LH = Cast<AFGConveyorLiftHologram>(H))
			{
				if (bTop)
				{
					const FVector Base = H->GetActorLocation();
					const FVector Top(Base.X, Base.Y, TopZ * 100.0);
					// Like the player's aim: a ray from 10 m away, level with the top, crossing the lift's axis.
					const FVector Side = H->GetActorRightVector() * 1000.0;
					FHitResult TopHit = MakePointHit(Top, nullptr, -H->GetActorRightVector());
					TopHit.TraceStart = Top - Side;
					TopHit.TraceEnd = Top + Side;
					if (!H->HasActorBegunPlay()) H->DispatchBeginPlay();
					const double Want = FMath::Abs(TopZ * 100.0 - Base.Z);
					bool bLiftDone = H->DoMultiStepPlacement(true);  // base click: on to the height step
					for (int32 t = 0; t < 40 && !bLiftDone; ++t)
					{
						H->UpdateHologramPlacement(TopHit);
						H->Tick(0.05f);
						if (t >= 3 && FMath::Abs(LH->GetHeight() - Want) < 150.0) break;
					}
					// Still at another height: set the top directly (the game builds the lift from mTopTransform),
					// rounded to the lift's step height.
					if (FMath::Abs(LH->GetHeight() - Want) >= 150.0)
					{
						if (FStructProperty* TP = FindFProperty<FStructProperty>(AFGConveyorLiftHologram::StaticClass(), TEXT("mTopTransform")))
						{
							float StepH = 100.f;
							if (FFloatProperty* SP = FindFProperty<FFloatProperty>(AFGConveyorLiftHologram::StaticClass(), TEXT("mStepHeight")))
							{
								StepH = FMath::Max(1.f, SP->GetPropertyValue_InContainer(LH));
							}
							FTransform* TT = TP->ContainerPtrToValuePtr<FTransform>(LH);
							FVector L = TT->GetTranslation();
							L.Z = FMath::RoundToDouble(Want / StepH) * StepH * (TopZ * 100.0 >= Base.Z ? 1.0 : -1.0);
							TT->SetTranslation(L);
							LH->Tick(0.05f);
						}
					}
					// The top opening faces the way the bottom one does; a tower's lift stands outside the floor and
					// must open back over it (Steve's copper tower: "Invalid Conveyor Belt shape" from the top).
					if (bTurn)
					{
						if (FStructProperty* TP = FindFProperty<FStructProperty>(AFGConveyorLiftHologram::StaticClass(), TEXT("mTopTransform")))
						{
							FTransform* TT = TP->ContainerPtrToValuePtr<FTransform>(LH);
							TT->SetRotation(FRotator(0.f, (float)TopTurn, 0.f).Quaternion() * TT->GetRotation());
							LH->Tick(0.05f);
						}
					}
					LiftNote = FString::Printf(TEXT(",\"liftHeight\":%.1f,\"liftBaseZ\":%.1f"), LH->GetHeight() / 100.0, Base.Z / 100.0);
				}
				else
				{
					LiftNote = TEXT(",\"note\":\"top_z not given: the lift is built at its minimum height\"");
				}
			}

			// Conveyor/pipeline attachments (splitters, mergers) must snap onto an existing
			// line: reproduce the build gun's snap so vanilla "must be built on ..." rules pass.
			if (bSnapToBelt && (H->IsA(AFGConveyorAttachmentHologram::StaticClass()) || H->IsA(AFGPipelineAttachmentHologram::StaticClass())))
			{
				AFGBuildable* BestLine = nullptr;
				double BestD = 1e9;
				for (AActor* A : World->GetCurrentLevel()->Actors)
				{
					AFGBuildable* B = Cast<AFGBuildable>(A);
					if (!B) continue;
					const FString BName = B->GetClass()->GetName();
					if (!BName.Contains(TEXT("Belt")) && !BName.Contains(TEXT("Pipeline")) && !BName.Contains(TEXT("Pipe"))) continue;
					FVector Sum = FVector::ZeroVector; int32 N = 0;
					TArray<UFGFactoryConnectionComponent*> Comps;
					B->GetComponents(Comps);
					for (UFGFactoryConnectionComponent* C : Comps) { if (C) { Sum += C->GetComponentLocation(); ++N; } }
					if (!N) continue;
					const double D = FVector::DistSquared(Sum / N, Target);
					if (D < BestD) { BestD = D; BestLine = B; }
				}
				if (BestLine && BestD < 3600.0) // within 36 m of a line
				{
					// Hit straight at the middle of the line, carrying one of its real
					// primitive components: IsValidHitResult only accepts conveyor hits.
					FVector LineMid = FVector::ZeroVector; int32 N = 0;
					TArray<UFGFactoryConnectionComponent*> CompsL;
					BestLine->GetComponents(CompsL);
					for (UFGFactoryConnectionComponent* C : CompsL) { if (C) { LineMid += C->GetComponentLocation(); ++N; } }
					LineMid /= N;
					FHitResult SnapHit = MakePointHit(LineMid, BestLine, -FVector::UpVector);
					for (UActorComponent* Cc : BestLine->GetComponents())
					{
						if (UPrimitiveComponent* P = Cast<UPrimitiveComponent>(Cc)) { SnapHit.Component = P; break; }
					}
					H->PreHologramPlacement(SnapHit, false);
					H->TryUpgrade(SnapHit);          // upgrade path: replace line segment with attachment
					H->TrySnapToActor(SnapHit);      // plain snap onto the line
					H->UpdateHologramPlacement(SnapHit);
				}
			}

			Result = FinishHoloBuild(H, World, TEXT("build"), bDry);
			if (Result.StartsWith(TEXT("{\"built\"")))
			{
				Result = Result.Left(Result.Len() - 1) + FString::Printf(TEXT(",\"product\":\"%s\"}"), *ProductName);
			}
			if (!LiftNote.IsEmpty() && Result.EndsWith(TEXT("}")))
			{
				Result = Result.Left(Result.Len() - 1) + LiftNote + TEXT("}");
			}
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	UFGFactoryConnectionComponent* FindConnectorNear(UWorld* World, const FVector& P, double RadiusUU, bool bWantOutput, FString& OutInfo)
	{
		UFGFactoryConnectionComponent* Best = nullptr;
		float BestDist = 1e30f;
		for (TActorIterator<AFGBuildable> It(World); It; ++It)
		{
			if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
			AFGBuildable* B = *It;
			if (!B || !IsValid(B) || B->IsValidLowLevelFast(true) == false) continue;
			TArray<UFGFactoryConnectionComponent*> Comps;
			B->GetComponents<UFGFactoryConnectionComponent>(Comps);
			for (UFGFactoryConnectionComponent* C : Comps)
			{
				if (!C) continue;
				const bool bOut = C->GetDirection() == EFactoryConnectionDirection::FCD_OUTPUT;
				if (bOut != bWantOutput) continue;
				const float D = FVector::Dist(C->GetComponentLocation(), P);
				if (D > RadiusUU || D >= BestDist) continue;
				Best = C;
				BestDist = D;
			}
		}
		if (Best)
		{
			AFGBuildable* Owner = Best->GetOuterBuildable();
			const FVector L = Best->GetComponentLocation();
			const FVector F = Best->GetForwardVector();
			FString To = TEXT("null");
			if (UFGFactoryConnectionComponent* O = Best->IsConnected() ? Best->GetConnection() : nullptr)
			{
				const FVector OL = O->GetComponentLocation();
				To = FString::Printf(TEXT("{\"class\":\"%s\",\"name\":\"%s\",\"at\":{\"x\":%.2f,\"y\":%.2f,\"z\":%.2f}}"),
					O->GetOwner() ? *O->GetOwner()->GetClass()->GetName() : TEXT("?"), *O->GetName(), OL.X / 100.0, OL.Y / 100.0, OL.Z / 100.0);
			}
			OutInfo = FString::Printf(TEXT("{\"class\":\"%s\",\"distance_m\":%.1f,\"connected\":%s,\"at\":{\"x\":%.2f,\"y\":%.2f,\"z\":%.2f},\"facing\":{\"x\":%.2f,\"y\":%.2f,\"z\":%.2f},\"name\":\"%s\",\"connectedTo\":%s}"),
				Owner ? *Owner->GetClass()->GetName() : TEXT("?"),
				BestDist / 100.0,
				Best->IsConnected() ? TEXT("true") : TEXT("false"),
				L.X / 100.0, L.Y / 100.0, L.Z / 100.0, F.X, F.Y, F.Z, *Best->GetName(), *To);
		}
		return Best;
	}

	FMcpToolResult ToolDismantle(const TSharedPtr<FJsonObject>& Args)
	{
		double X = 0, Y = 0, Z = 0;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y) || !Args->TryGetNumberField(TEXT("z"), Z))
		{
			return {true, TEXT("{\"error\":\"arguments x,y,z (meters) required\"}")};
		}
		double Radius = 30.0;
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		FString NameFilter;
		Args->TryGetStringField(TEXT("name"), NameFilter);
		bool bApply = true;
		Args->TryGetBoolField(TEXT("apply"), bApply);
		bool bForce = false;
		Args->TryGetBoolField(TEXT("force"), bForce);

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, X, Y, Z, Radius, &NameFilter, bApply, bForce, &Result]()
		{
			const FVector Center(X * 100.0, Y * 100.0, Z * 100.0);
			const FString F = LowerUnicode(NameFilter);
			AFGBuildable* Target = nullptr;
			float BestDist = TNumericLimits<float>::Max();
			for (TActorIterator<AFGBuildable> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
				AFGBuildable* B = *It;
				if (!B || !IsValid(B) || B->IsValidLowLevelFast(true) == false) continue;
				if (!F.IsEmpty() && !LowerUnicode(B->GetClass()->GetName()).Contains(F)) continue;
				const float D = FVector::DistSquared(B->GetActorLocation(), Center);
				if (D > static_cast<float>(Radius * Radius) * 10000.0f) continue;
				if (D < BestDist)
				{
					BestDist = D;
					Target = B;
				}
			}
			if (!Target)
			{
				Result = TEXT("{\"error\":\"no buildable in radius\"}");
				return;
			}
			const FString Cls = Target->GetClass()->GetName();
			// Dec 30: Dismantle on a lightweight-instanced buildable (foundations, walls: the actor is only a
			// temporary or a template) hit an assertion in AFGBuildable::Dismantle and crashed the game.
			// Those go through lightweight_remove instead.
			if (Target->GetIsLightweightTemporary() || Target->ManagedByLightweightBuildableSubsystem())
			{
				Result = FString::Printf(TEXT("{\"error\":\"%s is a lightweight (instanced) buildable: use lightweight_remove\",\"class\":\"%s\"}"), *Cls, *Cls);
				return;
			}
			if (!bApply)
			{
				Result = FString::Printf(TEXT("{\"target\":\"%s\",\"distance_m\":%.1f,\"apply\":false}"), *Cls, FMath::Sqrt(BestDist) / 100.0);
				return;
			}
			// Interface C++ thunks (CanDismantle/Dismantle) crash due to header/game layout drift;
			// dispatch the BlueprintCallable events via reflection instead (resolved by the game itself).
			UFunction* DismantleFn = Target->FindFunction(FName(TEXT("Dismantle")));
			if (!DismantleFn)
			{
				Result = FString::Printf(TEXT("{\"error\":\"dismantle function not found\",\"class\":\"%s\"}"), *Cls);
				return;
			}
			// Respect the game's own "can this be dismantled" (the HUB and some story pieces can't).
			if (UFunction* CF = Target->FindFunction(FName(TEXT("CanDismantle"))))
			{
				TArray<uint8> CB;
				CB.SetNumZeroed(FMath::Max<int32>(CF->ParmsSize, 1));
				Target->ProcessEvent(CF, CB.GetData());
				FBoolProperty* RetP = CastField<FBoolProperty>(CF->GetReturnProperty());
				if (RetP && !RetP->GetPropertyValue_InContainer(CB.GetData()))
				{
					Result = FString::Printf(TEXT("{\"error\":\"the game says this can't be dismantled\",\"class\":\"%s\"}"), *Cls);
					return;
				}
			}
			// Refund like the build gun: the game's own GetDismantleRefund (build cost, plus what the building
			// holds) goes into the player's inventory. If it doesn't all fit, nothing is dismantled.
			TArray<FInventoryStack> Refund;
			bool bRefundRead = false;
			APlayerController* PC = World->GetFirstPlayerController();
			AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
			UFGInventoryComponent* Inv = Char ? Char->GetInventory() : nullptr;
			if (UFunction* RF = Target->FindFunction(FName(TEXT("GetDismantleRefund"))))
			{
				AFGGameState* GS = World->GetGameState<AFGGameState>();
				// With No Build Cost the game refunds only what the building holds, never its cost (no free items).
				const bool bNoCost = ReadBoolProp(GS, TEXT("mCheatNoCost")) ||
					ReadBoolProp(PC ? (UObject*)PC->PlayerState : nullptr, TEXT("NoBuildCost")) || FreeBuilds(World);
				TArray<uint8> Buf;
				Buf.SetNumZeroed(FMath::Max<int32>(RF->ParmsSize, 1));
				for (TFieldIterator<FProperty> It(RF); It && It->HasAnyPropertyFlags(CPF_Parm); ++It) It->InitializeValue_InContainer(Buf.GetData());
				FArrayProperty* OutP = nullptr;
				for (TFieldIterator<FProperty> It(RF); It && It->HasAnyPropertyFlags(CPF_Parm); ++It)
				{
					if (FArrayProperty* AP = CastField<FArrayProperty>(*It)) OutP = AP;
					else if (FBoolProperty* BP = CastField<FBoolProperty>(*It)) BP->SetPropertyValue_InContainer(Buf.GetData(), bNoCost);
				}
				if (OutP)
				{
					Target->ProcessEvent(RF, Buf.GetData());
					Refund = *OutP->ContainerPtrToValuePtr<TArray<FInventoryStack>>(Buf.GetData());
					bRefundRead = true;
				}
				for (TFieldIterator<FProperty> It(RF); It && It->HasAnyPropertyFlags(CPF_Parm); ++It) It->DestroyValue_InContainer(Buf.GetData());
			}
			if (bRefundRead && Inv && !Refund.IsEmpty() && !Inv->HasEnoughSpaceForStacks(Refund) && !bForce)
			{
				int32 N = 0;
				for (const FInventoryStack& S : Refund) N += S.NumItems;
				Result = FString::Printf(TEXT("{\"error\":\"the player's inventory has no room for the refund (%d items), so nothing was dismantled\",\"class\":\"%s\"}"), N, *Cls);
				return;
			}
			// Post-kill verification; optional force=true hard-destroys if the game's
			// Dismantle event leaves the actor alive (skips refunds).
			Target->ProcessEvent(DismantleFn, nullptr);
			bool bDead = !IsValid(Target) || Target->IsValidLowLevelFast(true) == false;
			// Some buildings (power poles) only schedule their removal; finish it now so the refund is paid once.
			if (!bDead)  // CanDismantle said yes and the game's event ran
			{
				Target->K2_DestroyActor();
				bDead = !IsValid(Target) || Target->IsValidLowLevelFast(true) == false;
			}
			FString Ref;
			if (bDead && Inv)
			{
				for (const FInventoryStack& S : Refund)
				{
					if (S.NumItems <= 0 || !S.Item.GetItemClass()) continue;
					const int32 Added = Inv->AddStack(S, true);
					if (!Ref.IsEmpty()) Ref += TEXT(",");
					Ref += FString::Printf(TEXT("\"%s\":%d"), *ItemName(S.Item.GetItemClass()).ReplaceCharWithEscapedChar(), Added);
				}
			}
			Result = FString::Printf(TEXT("{\"dismantled\":\"%s\",\"gone\":%s,\"refunded\":{%s}}"), *Cls, bDead ? TEXT("true") : TEXT("false"), *Ref);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolBuildMany(const TSharedPtr<FJsonObject>& Args)
	{
		const TArray<TSharedPtr<FJsonValue>>* Items = nullptr;
		if (!Args->TryGetArrayField(TEXT("items"), Items) || !Items || Items->IsEmpty())
		{
			return {true, TEXT("{\"error\":\"items[] required\"}")};
		}
		FString Results;
		int32 Built = 0, Failed = 0, N = 0;
		for (const TSharedPtr<FJsonValue>& V : *Items)
		{
			const TSharedPtr<FJsonObject>* IO = nullptr;
			if (!V->TryGetObject(IO) || !IO || !(*IO).IsValid()) continue;
			FMcpToolResult R = ToolBuild(*IO);
			++N;
			if (R.Text.Contains(TEXT("\"built\"")) || R.Text.Contains(TEXT("\"valid\":true"))) ++Built; else ++Failed;
			if (!Results.IsEmpty()) Results += TEXT(",");
			Results += R.Text;
		}
		return {false, FString::Printf(TEXT("{\"requested\":%d,\"processed\":%d,\"built\":%d,\"failed\":%d,\"results\":[%s]}"),
			Items->Num(), N, Built, Failed, *Results)};
	}

	FMcpToolResult ToolBuildBeltInner(const TSharedPtr<FJsonObject>& Args);

	FMcpToolResult ToolBuildBelt(const TSharedPtr<FJsonObject>& Args)
	{
		bool bAllow = false;
		Args->TryGetBoolField(TEXT("allow_clip"), bAllow);
		GMcpAllowClip = bAllow;
		FMcpToolResult R = ToolBuildBeltInner(Args);
		GMcpAllowClip = false;
		return R;
	}

	FMcpToolResult ToolBuildBeltInner(const TSharedPtr<FJsonObject>& Args)
	{
		double FX = 0, FY = 0, FZ = 0, TX = 0, TY = 0, TZ = 0;
		if (!Args->TryGetNumberField(TEXT("from_x"), FX) || !Args->TryGetNumberField(TEXT("from_y"), FY) || !Args->TryGetNumberField(TEXT("from_z"), FZ) ||
			!Args->TryGetNumberField(TEXT("to_x"), TX) || !Args->TryGetNumberField(TEXT("to_y"), TY) || !Args->TryGetNumberField(TEXT("to_z"), TZ))
		{
			return {true, TEXT("{\"error\":\"from_x,from_y,from_z,to_x,to_y,to_z (meters) required\"}")};
		}
		double Radius = 6.0;
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		// The game's display name has a dot ("Conveyor Belt Mk.1"); "Mk1" matches nothing.
		FString BeltQuery = TEXT("Conveyor Belt Mk.1");
		Args->TryGetStringField(TEXT("query"), BeltQuery);
		// mode: "straight" (orthogonal, only 90-degree corners) or "curve" (free spline),
		// mirroring the in-game build-mode toggle. via: intermediate anchor points [m].
		FString BeltMode;
		Args->TryGetStringField(TEXT("mode"), BeltMode);
		int32 MaxSteps = 10;
		Args->TryGetNumberField(TEXT("max_steps"), MaxSteps);
		MaxSteps = FMath::Clamp(MaxSteps, 1, 40);
		bool DryRun = false;
		const bool bDry = Args->TryGetBoolField(TEXT("dry_run"), DryRun) && DryRun;
		TArray<FVector> ViaPts;
		if (const TArray<TSharedPtr<FJsonValue>>* ViaArr = nullptr; Args->TryGetArrayField(TEXT("via"), ViaArr))
		{
			for (const TSharedPtr<FJsonValue>& V : *ViaArr)
			{
				const TSharedPtr<FJsonObject>* VO = nullptr;
				if (!V->TryGetObject(VO) || !VO) continue;
				double vx = 0, vy = 0, vz = 0;
				(*VO)->TryGetNumberField(TEXT("x"), vx);
				(*VO)->TryGetNumberField(TEXT("y"), vy);
				(*VO)->TryGetNumberField(TEXT("z"), vz);
				ViaPts.Add(FVector(vx * 100.0, vy * 100.0, vz * 100.0));
			}
		}

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, FX, FY, FZ, TX, TY, TZ, Radius, &BeltQuery, &BeltMode, MaxSteps, bDry, DryRun, &ViaPts, &Result]()
		{
			const FVector A(FX * 100.0, FY * 100.0, FZ * 100.0);
			const FVector B(TX * 100.0, TY * 100.0, TZ * 100.0);
			FString AInfo, BInfo;
			UFGFactoryConnectionComponent* OutConn = FindConnectorNear(World, A, Radius * 100.0, true, AInfo);
			UFGFactoryConnectionComponent* InConn = FindConnectorNear(World, B, Radius * 100.0, false, BInfo);
			const bool bFreeEnd = (OutConn != nullptr) && (InConn == nullptr);
			if (!OutConn || (!InConn && !bFreeEnd))
			{
				Result = FString::Printf(TEXT("{\"error\":\"connector not found\",\"fromOutput\":%s,\"toInput\":%s}"),
					OutConn ? *AInfo : TEXT("null"), InConn ? *BInfo : TEXT("null"));
				return;
			}

			TSubclassOf<UFGRecipe> Recipe = nullptr;
			FString ProductName;
			TArray<FString> Near;
			if (!ResolveBuildRecipe(BeltQuery, Recipe, ProductName, Near))
			{
				FString List;
				for (const FString& N : Near) { List += N + TEXT("; "); }
				Result = FString::Printf(TEXT("{\"error\":\"no belt recipe matched\",\"nearMatches\":[\"%s\"]}"), *List);
				return;
			}
			{
				// Belt cost grows with length; the game's own check catches the rest of the cost.
				const FString Block = FairPlayBlock(World, Recipe, ProductName);
				if (!Block.IsEmpty()) { Result = Block; return; }
			}

			APlayerController* PC = World->GetFirstPlayerController();
			AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
			if (!Char)
			{
				for (TActorIterator<AFGCharacterPlayer> PIt(World); PIt; ++PIt)
				{
					if (*PIt && IsValid(*PIt)) { Char = *PIt; break; }
				}
			}

			const FVector P0 = OutConn->GetComponentLocation();
			AFGHologram* H = AFGHologram::SpawnHologramFromRecipe(Recipe, Char ? (AActor*)Char : (AActor*)World->GetWorldSettings(), P0, Char);
			if (!H)
			{
				Result = FString::Printf(TEXT("{\"error\":\"belt hologram spawn failed for recipe %s\"}"), *Recipe->GetName());
				return;
			}
			if (!H->HasActorBegunPlay())
			{
				H->DispatchBeginPlay();
			}

			const FHitResult HitFrom = MakePointHit(P0, OutConn->GetOuterBuildable(), OutConn->GetForwardVector());
			FHitResult HitTo = InConn
				? MakePointHit(InConn->GetComponentLocation(), InConn->GetOuterBuildable(), InConn->GetForwardVector())
				: MakePointHit(B, nullptr, FVector(0.f, 0.f, 1.f));
			if (!InConn)
			{
				// A free end stands on a conveyor pole: aim at the real ground or floor under the point, like the
				// build gun, so the pole hologram has a surface (a made-up hit never let the placement finish).
				FHitResult G;
				FCollisionQueryParams Params(FName(TEXT("McpBeltEnd")));
				Params.AddIgnoredActor(H);
				for (ECollisionChannel Ch : { ECC_Visibility, ECC_WorldStatic })
				{
					if (World->LineTraceSingleByChannel(G, B + FVector(0, 0, 500.0), B - FVector(0, 0, 3000.0), Ch, Params))
					{
						HitTo = G;
						break;
					}
				}
			}

			// Native build modes: read mBuildModeStraight / mBuildModeCurve off the
			// hologram (blueprint classes, names not hardcoded) and override.
			FString ModeNote;
			if (!BeltMode.IsEmpty())
			{
				const bool bCurve = BeltMode.Equals(TEXT("curve"), ESearchCase::IgnoreCase);
				const FName PropName(bCurve ? TEXT("mBuildModeCurve") : TEXT("mBuildModeStraight"));
				UClass* ModeCls = nullptr;
				for (UClass* C = H->GetClass(); C && !ModeCls; C = C->GetSuperClass())
				{
					if (FClassProperty* CP = FindFProperty<FClassProperty>(C, PropName))
					{
						ModeCls = Cast<UClass>(CP->GetObjectPropertyValue_InContainer(H));
					}
				}
				if (ModeCls)
				{
					H->SetBuildModeOverride(ModeCls);
					ModeNote = bCurve ? TEXT("curve") : TEXT("straight");
				}
				else
				{
					ModeNote = FString::Printf(TEXT("mode '%s' unavailable"), *BeltMode);
				}
			}

			// Simulate the player: aim at the output connector (hologram snaps), click,
			// then keep aiming at the input connector and clicking until the spline
			// hologram reports its placement as finished. The game routes the spline
			// (bends, inclines, support poles) and connects both ends in Construct.
			H->UpdateHologramPlacement(HitFrom);
			for (const FVector& VP : ViaPts)
			{
				H->UpdateHologramPlacement(MakePointHit(VP, nullptr, FVector(0.f, 0.f, 1.f)));
				H->DoMultiStepPlacement(true);
			}
			bool bDone = false;
			for (int32 i = 0; i < MaxSteps && !bDone; ++i)
			{
				if (H->DoMultiStepPlacement(true))
				{
					bDone = true;
					break;
				}
				H->UpdateHologramPlacement(HitTo);
				// Same trick as FinishHoloBuild: the game keeps FGCDInitializing on
				// the list until the hologram ticks a few times; pump its Tick() so
				// multi-step placement can actually finish within one synchronous call.
				if (!H->HasActorBegunPlay())
				{
					H->DispatchBeginPlay();
				}
				for (int32 t = 0; t < 20 && !bDone; ++t)
				{
					H->Tick(0.05f);
					for (AFGHologram* Child : H->GetHologramChildren())  // a free end's conveyor pole is a child hologram
					{
						if (Child && !Child->HasActorBegunPlay()) Child->DispatchBeginPlay();
						if (Child) Child->Tick(0.05f);
					}
					if (H->DoMultiStepPlacement(true))
					{
						bDone = true;
						break;
					}
					H->UpdateHologramPlacement(HitTo);
				}
			}
			if (!bDone)
			{
				// Dry-run parity: if the only remaining disqualifiers are init/soft,
				// let FinishHoloBuild's dry path report validity instead of failing.
				bool bSoftOnly = true;
				TArray<TSubclassOf<UFGConstructDisqualifier>> DqBelt;
				H->GetConstructDisqualifiers(DqBelt);
				for (TSubclassOf<UFGConstructDisqualifier> D : DqBelt)
				{
					if (!D || !McpTolerable(D, H))
					{
						bSoftOnly = false;
						break;
					}
				}
				// A free end: the spline already reaches the end pole (build step "place pole or snap ending" or later),
				// but the step won't advance without real input frames. Construct it as it stands, like the
				// connector case (FGCDInitializing is UI noise there too). Hard disqualifiers still stop it.
				int32 FreeStep = -1;
				if (AFGSplineHologram* SH = Cast<AFGSplineHologram>(H)) FreeStep = (int32)SH->GetCurrentBuildStep();
				const bool bFreeReady = bFreeEnd && bSoftOnly && FreeStep >= (int32)ESplineHologramBuildStep::SHBS_PlacePoleOrSnapEnding;
				if (!(bDry && bSoftOnly) && !bFreeReady)
				{
					FString Dq = HoloDisqualifierText(H);
					for (AFGHologram* Child : H->GetHologramChildren())
					{
						if (Child) Dq += FString::Printf(TEXT("; child %s: %s"), *Child->GetClass()->GetName(), *HoloDisqualifierText(Child));
					}
					int32 Step = -1;
					if (AFGSplineHologram* SH = Cast<AFGSplineHologram>(H)) Step = (int32)SH->GetCurrentBuildStep();
					H->Destroy();
					Result = FString::Printf(TEXT("{\"error\":\"belt placement did not complete\",\"reasons\":\"%s\",\"step\":%d,\"canNext\":%s}"), *Dq, Step, TEXT("?"));
					return;
				}
			}

			// Belt straight onto belt (Steve, Dec 29: "belts can be continuous"): when the start is another belt's
			// loose end, make sure the hologram's own snapped start is that connector, so the game's Construct joins
			// the two belts itself (before the new belt reaches the belt subsystem), as when a player snaps one on.
			FString SnapNote;
			if (OutConn && !OutConn->IsConnected() && OutConn->GetOuterBuildable() && OutConn->GetOuterBuildable()->IsA(AFGBuildableConveyorBelt::StaticClass()))
			{
				if (FObjectProperty* SP = FindFProperty<FObjectProperty>(H->GetClass(), TEXT("mSnappedConnectionComponents")))
				{
					UObject* Was = SP->GetObjectPropertyValue(SP->ContainerPtrToValuePtr<void>(H, 0));
					if (Was != OutConn) SP->SetObjectPropertyValue(SP->ContainerPtrToValuePtr<void>(H, 0), OutConn);
					SnapNote = FString::Printf(TEXT(",\"startSnap\":\"%s\""), Was == OutConn ? TEXT("game") : (Was ? TEXT("replaced") : TEXT("set")));
				}
			}
			Result = FinishHoloBuild(H, World, TEXT("build_belt"), bDry);
			if (!SnapNote.IsEmpty() && Result.StartsWith(TEXT("{\"built\"")))
			{
				SnapNote += FString::Printf(TEXT(",\"joinedStart\":%s"), OutConn->IsConnected() ? TEXT("true") : TEXT("false"));
				Result = Result.Left(Result.Len() - 1) + SnapNote + TEXT("}");
			}
			if (bDry && Result.StartsWith(TEXT("{\"dryRun\"")))  // which connectors the belt would join
			{
				Result = Result.Left(Result.Len() - 1) + FString::Printf(TEXT(",\"from\":%s,\"to\":%s}"), *AInfo, BInfo.IsEmpty() ? TEXT("null") : *BInfo);
			}
			if (Result.StartsWith(TEXT("{\"built\"")))
			{
				FString FreeEnd;
				if (bFreeEnd)  // where the next belt of a long run starts: this belt's own loose output, on its pole
				{
					FString EInfo;
					// Only a belt's own loose end counts (a nearby lift's or machine's free output once came back here).
					UFGFactoryConnectionComponent* E = FindConnectorNear(World, B, 300.0, true, EInfo);
					if (E && !E->IsConnected() && E->GetOuterBuildable() && E->GetOuterBuildable()->IsA(AFGBuildableConveyorBelt::StaticClass()))
					{
						const FVector EL = E->GetComponentLocation();
						FreeEnd = FString::Printf(TEXT(",\"freeEnd\":{\"x\":%.2f,\"y\":%.2f,\"z\":%.2f}"), EL.X / 100.0, EL.Y / 100.0, EL.Z / 100.0);
					}
				}
				Result = Result.Left(Result.Len() - 1) + FString::Printf(TEXT(",\"product\":\"%s\",\"from\":%s,\"to\":%s%s%s}"), *ProductName, *AInfo, BInfo.IsEmpty() ? TEXT("null") : *BInfo, ModeNote.IsEmpty() ? TEXT("") : *FString::Printf(TEXT(",\"mode\":\"%s\""), *ModeNote), *FreeEnd);
			}
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	// ---------- Pipes (Dec 30, coal power) ----------

	FString PipeConnJson(UFGPipeConnectionComponentBase* C)
	{
		const FVector L = C->GetComponentLocation();
		const FVector N = C->GetConnectorNormal();
		const EPipeConnectionType T = C->GetPipeConnectionType();
		const TCHAR* TN = T == EPipeConnectionType::PCT_CONSUMER ? TEXT("consumer") : T == EPipeConnectionType::PCT_PRODUCER ? TEXT("producer")
			: T == EPipeConnectionType::PCT_ANY ? TEXT("any") : TEXT("snap_only");
		AActor* O = C->GetOwner();
		return FString::Printf(TEXT("{\"class\":\"%s\",\"x\":%.2f,\"y\":%.2f,\"z\":%.2f,\"nx\":%.2f,\"ny\":%.2f,\"nz\":%.2f,\"type\":\"%s\",\"connected\":%s}"),
			O ? *O->GetClass()->GetName() : TEXT("?"), L.X / 100.0, L.Y / 100.0, L.Z / 100.0, N.X, N.Y, N.Z, TN, C->IsConnected() ? TEXT("true") : TEXT("false"));
	}

	// The nearest free fluid connector (hypertube connectors are another class and are left out).
	UFGPipeConnectionComponent* FindPipeConnNear(UWorld* World, const FVector& P, double RadiusUU, bool bPipesOnly = false)
	{
		UFGPipeConnectionComponent* Best = nullptr;
		double BestD = RadiusUU;
		for (TActorIterator<AFGBuildable> It(World); It; ++It)
		{
			AFGBuildable* B = *It;
			if (!B || !IsValid(B) || (bPipesOnly && !B->IsA(AFGBuildablePipeline::StaticClass()))) continue;
			TArray<UFGPipeConnectionComponent*> Cs;
			B->GetComponents<UFGPipeConnectionComponent>(Cs);
			for (UFGPipeConnectionComponent* C : Cs)
			{
				if (!C || C->IsConnected() || C->GetPipeConnectionType() == EPipeConnectionType::PCT_SNAP_ONLY) continue;
				const double D = FVector::Dist(C->GetComponentLocation(), P);
				if (D <= BestD) { Best = C; BestD = D; }
			}
		}
		return Best;
	}

	FMcpToolResult ToolPipeCheck(const TSharedPtr<FJsonObject>& Args)
	{
		double X = 0, Y = 0, R = 60.0;
		if (!Args->TryGetNumberField(TEXT("near_x"), X) || !Args->TryGetNumberField(TEXT("near_y"), Y))
			return {true, TEXT("{\"error\":\"near_x,near_y (meters) required\"}")};
		Args->TryGetNumberField(TEXT("radius_m"), R);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, X, Y, R, &Result]()
		{
			const FVector2D C(X * 100.0, Y * 100.0);
			FString Conns, Pipes, Gens;
			auto Add = [](FString& S, const FString& Row) { if (!S.IsEmpty()) S += TEXT(","); S += Row; };
			for (TActorIterator<AFGBuildable> It(World); It; ++It)
			{
				AFGBuildable* B = *It;
				if (!B || !IsValid(B)) continue;
				const FVector L = B->GetActorLocation();
				if (FVector2D::Distance(FVector2D(L.X, L.Y), C) > R * 100.0) continue;
				TArray<UFGPipeConnectionComponent*> Cs;
				B->GetComponents<UFGPipeConnectionComponent>(Cs);
				for (UFGPipeConnectionComponent* PC : Cs) if (PC) Add(Conns, PipeConnJson(PC));
				if (AFGBuildablePipeline* Pipe = Cast<AFGBuildablePipeline>(B))
					Add(Pipes, FString::Printf(TEXT("{\"x\":%.1f,\"y\":%.1f,\"z\":%.1f,\"content\":%.2f,\"max\":%.2f}"),
						L.X / 100.0, L.Y / 100.0, L.Z / 100.0, Pipe->GetIndicatorContent(), Pipe->GetMaxContent()));
				if (AFGBuildableGeneratorFuel* G = Cast<AFGBuildableGeneratorFuel>(B))
					Add(Gens, FString::Printf(TEXT("{\"class\":\"%s\",\"x\":%.1f,\"y\":%.1f,\"z\":%.1f,\"hasFuel\":%s,\"fuel\":%.3f,\"needsWater\":%s,\"hasWater\":%s,\"water\":%.3f}"),
						*G->GetClass()->GetName(), L.X / 100.0, L.Y / 100.0, L.Z / 100.0, G->HasFuel() ? TEXT("true") : TEXT("false"), G->GetFuelAmount(),
						G->GetRequiresSupplementalResource() ? TEXT("true") : TEXT("false"), G->HasSupplementalResource() ? TEXT("true") : TEXT("false"), G->GetSupplementalAmount()));
			}
			Result = FString::Printf(TEXT("{\"connectors\":[%s],\"pipes\":[%s],\"generators\":[%s]}"), *Conns, *Pipes, *Gens);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolBuildPipe(const TSharedPtr<FJsonObject>& Args)
	{
		double FX = 0, FY = 0, FZ = 0, TX = 0, TY = 0, TZ = 0, Radius = 3.0;
		if (!Args->TryGetNumberField(TEXT("from_x"), FX) || !Args->TryGetNumberField(TEXT("from_y"), FY) || !Args->TryGetNumberField(TEXT("from_z"), FZ) ||
			!Args->TryGetNumberField(TEXT("to_x"), TX) || !Args->TryGetNumberField(TEXT("to_y"), TY) || !Args->TryGetNumberField(TEXT("to_z"), TZ))
			return {true, TEXT("{\"error\":\"from_x,from_y,from_z,to_x,to_y,to_z (meters) required\"}")};
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		FString Query = TEXT("Pipeline Mk.1");
		Args->TryGetStringField(TEXT("query"), Query);
		bool bDry = false;
		Args->TryGetBoolField(TEXT("dry_run"), bDry);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, FX, FY, FZ, TX, TY, TZ, Radius, &Query, bDry, &Result]()
		{
			const FVector A(FX * 100.0, FY * 100.0, FZ * 100.0), B(TX * 100.0, TY * 100.0, TZ * 100.0);
			UFGPipeConnectionComponent* From = FindPipeConnNear(World, A, Radius * 100.0);
			UFGPipeConnectionComponent* To = FindPipeConnNear(World, B, Radius * 100.0);
			if (!From || From == To)
			{
				Result = TEXT("{\"error\":\"no free pipe connector at the start (or both ends are the same one)\"}");
				return;
			}
			TSubclassOf<UFGRecipe> Recipe = nullptr;
			FString ProductName;
			TArray<FString> Near;
			if (!ResolveBuildRecipe(Query, Recipe, ProductName, Near))
			{
				Result = FString::Printf(TEXT("{\"error\":\"no pipe recipe matched\",\"nearMatches\":\"%s\"}"), *FString::Join(Near, TEXT("; ")));
				return;
			}
			const FString Block = FairPlayBlock(World, Recipe, ProductName);
			if (!Block.IsEmpty()) { Result = Block; return; }
			APlayerController* PC = World->GetFirstPlayerController();
			AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
			const FVector P0 = From->GetComponentLocation();
			AFGHologram* H = AFGHologram::SpawnHologramFromRecipe(Recipe, Char ? (AActor*)Char : (AActor*)World->GetWorldSettings(), P0, Char);
			if (!H || !H->IsA(AFGPipelineHologram::StaticClass()))
			{
				if (H) H->Destroy();
				Result = FString::Printf(TEXT("{\"error\":\"'%s' is not a pipeline\"}"), *ProductName);
				return;
			}
			if (!H->HasActorBegunPlay()) H->DispatchBeginPlay();
			const FString FromInfo = PipeConnJson(From), ToInfo = To ? PipeConnJson(To) : FString(TEXT("null"));
			FHitResult HitTo = To ? MakePointHit(To->GetComponentLocation(), Cast<AFGBuildable>(To->GetOwner()), To->GetConnectorNormal())
				: MakePointHit(B, nullptr, FVector(0.f, 0.f, 1.f));
			if (!To)  // a loose end stands on a pipeline support: aim at the real ground, like the build gun
			{
				FHitResult G;
				FCollisionQueryParams Params(FName(TEXT("McpPipeEnd")));
				Params.AddIgnoredActor(H);
				for (ECollisionChannel Ch : { ECC_Visibility, ECC_WorldStatic })
					if (World->LineTraceSingleByChannel(G, B + FVector(0, 0, 500.0), B - FVector(0, 0, 3000.0), Ch, Params)) { HitTo = G; break; }
			}
			H->UpdateHologramPlacement(MakePointHit(P0, Cast<AFGBuildable>(From->GetOwner()), From->GetConnectorNormal()));
			bool bDone = false;
			for (int32 i = 0; i < 10 && !bDone; ++i)
			{
				if (H->DoMultiStepPlacement(true)) { bDone = true; break; }
				H->UpdateHologramPlacement(HitTo);
				for (int32 t = 0; t < 20 && !bDone; ++t)
				{
					H->Tick(0.05f);
					for (AFGHologram* Child : H->GetHologramChildren())
					{
						if (Child && !Child->HasActorBegunPlay()) Child->DispatchBeginPlay();
						if (Child) Child->Tick(0.05f);
					}
					if (H->DoMultiStepPlacement(true)) bDone = true;
					else H->UpdateHologramPlacement(HitTo);
				}
			}
			if (!bDone)
			{
				bool bSoft = true;
				TArray<TSubclassOf<UFGConstructDisqualifier>> Dq;
				H->GetConstructDisqualifiers(Dq);
				for (TSubclassOf<UFGConstructDisqualifier> D : Dq) bSoft &= D && McpTolerable(D, H);
				const int32 Step = (int32)Cast<AFGSplineHologram>(H)->GetCurrentBuildStep();
				if (!bSoft || Step < (int32)ESplineHologramBuildStep::SHBS_PlacePoleOrSnapEnding)
				{
					Result = FString::Printf(TEXT("{\"error\":\"pipe placement did not complete\",\"reasons\":\"%s\",\"step\":%d,\"from\":%s,\"to\":%s}"),
						*HoloDisqualifierText(H), Step, *FromInfo, *ToInfo);
					H->Destroy();
					return;
				}
			}
			// Both ends must be the connectors asked for, or the game's Construct would leave the pipe unjoined.
			if (FObjectProperty* SP = FindFProperty<FObjectProperty>(H->GetClass(), TEXT("mSnappedConnectionComponents")))
			{
				UObject* S0 = SP->GetObjectPropertyValue(SP->ContainerPtrToValuePtr<void>(H, 0));
				UObject* S1 = SP->GetObjectPropertyValue(SP->ContainerPtrToValuePtr<void>(H, 1));
				if (S0 != From || (To && S1 != To))
				{
					H->Destroy();
					Result = FString::Printf(TEXT("{\"error\":\"the pipe did not snap to %s\",\"from\":%s,\"to\":%s}"),
						S0 != From ? TEXT("its start") : TEXT("its end"), *FromInfo, *ToInfo);
					return;
				}
			}
			Result = FinishHoloBuild(H, World, TEXT("build_pipe"), bDry);
			FString Extra = FString::Printf(TEXT(",\"from\":%s,\"to\":%s"), *FromInfo, *ToInfo);
			if (Result.StartsWith(TEXT("{\"built\"")))
			{
				Extra += FString::Printf(TEXT(",\"joinedStart\":%s"), From->IsConnected() ? TEXT("true") : TEXT("false"));
				if (To) Extra += FString::Printf(TEXT(",\"joinedEnd\":%s"), To->IsConnected() ? TEXT("true") : TEXT("false"));
				else if (UFGPipeConnectionComponent* E = FindPipeConnNear(World, B, 400.0, true))
					Extra += FString::Printf(TEXT(",\"freeEnd\":%s"), *PipeConnJson(E));
			}
			if (Result.EndsWith(TEXT("}"))) Result = Result.Left(Result.Len() - 1) + Extra + TEXT("}");
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	UFGPowerConnectionComponent* FindPowerConnectorNear(UWorld* World, const FVector& P, double RadiusUU, FString& OutInfo)
	{
		UFGPowerConnectionComponent* Best = nullptr;
		float BestDist = 1e30f;
		for (TActorIterator<AFGBuildable> It(World); It; ++It)
		{
			if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
			AFGBuildable* B = *It;
			if (!B || !IsValid(B) || B->IsValidLowLevelFast(true) == false) continue;
			if (!IsValid(B)) continue;
			TArray<UFGPowerConnectionComponent*> Comps;
			B->GetComponents<UFGPowerConnectionComponent>(Comps);
			for (UFGPowerConnectionComponent* C : Comps)
			{
				if (!C) continue;
				const float D = FVector::Dist(C->GetComponentLocation(), P);
				if (D > RadiusUU || D >= BestDist) continue;
				Best = C;
				BestDist = D;
			}
		}
		if (Best)
		{
			AActor* Owner = Best->GetOwner();
			OutInfo = FString::Printf(TEXT("{\"class\":\"%s\",\"distance_m\":%.1f}"),
				Owner ? *Owner->GetClass()->GetName() : TEXT("?"), BestDist / 100.0);
		}
		return Best;
	}

	// ---------- Power rules (fair play): wire length and connector slots ----------

	// Free wire slots on a connector (a Power Pole Mk.1 takes 4 wires). -1 when unknown.
	int32 FreeSlots(UFGPowerConnectionComponent* C)
	{
		if (!C) return -1;
		struct { int32 R = -1; } P;
		if (UFunction* F = C->FindFunction(FName(TEXT("GetNumFreeConnections")))) { C->ProcessEvent(F, &P); return P.R; }
		return -1;
	}

	UClass* WireClass()
	{
		TArray<FString> NearW;
		UClass* WireCls = FindClassByPattern(AFGBuildableWire::StaticClass(), TEXT("PowerLine"), NearW);
		if (!WireCls)
			WireCls = StaticLoadClass(AFGBuildableWire::StaticClass(), nullptr,
				TEXT("/Game/FactoryGame/Buildable/Factory/PowerLine/Build_PowerLine.Build_PowerLine_C"));
		return WireCls;
	}

	// The longest power line the game allows (cm), read from the wire's defaults.
	double MaxWireCm()
	{
		UClass* WireCls = WireClass();
		UObject* CDO = WireCls ? WireCls->GetDefaultObject() : nullptr;
		FFloatProperty* P = CastField<FFloatProperty>(FindProp(CDO, TEXT("mMaxLength")));
		const double V = P ? (double)P->GetPropertyValue_InContainer(CDO) : 0.0;
		return V > 0.0 ? V : 10000.0;
	}

	UObject* CircuitOfConn(UFGPowerConnectionComponent* C)
	{
		UObject* Circ = nullptr;
		if (C)
			if (UFunction* F = C->FindFunction(FName(TEXT("GetPowerCircuit")))) C->ProcessEvent(F, &Circ);
		return Circ;
	}

	FMcpToolResult ToolWire(const TSharedPtr<FJsonObject>& Args)
	{
		double AX = 0, AY = 0, AZ = 0, BX = 0, BY = 0, BZ = 0, RA = 12.0, RB = 12.0;
		if (!Args->TryGetNumberField(TEXT("x1"), AX) || !Args->TryGetNumberField(TEXT("y1"), AY) || !Args->TryGetNumberField(TEXT("z1"), AZ) ||
			!Args->TryGetNumberField(TEXT("x2"), BX) || !Args->TryGetNumberField(TEXT("y2"), BY) || !Args->TryGetNumberField(TEXT("z2"), BZ))
			return {true, TEXT("{\"error\":\"x1,y1,z1,x2,y2,z2 (meters) required\"}")};
		Args->TryGetNumberField(TEXT("r1"), RA);
		Args->TryGetNumberField(TEXT("r2"), RB);

		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, AX, AY, AZ, BX, BY, BZ, RA, RB, &Result]()
		{
			const FVector A(AX * 100.0, AY * 100.0, AZ * 100.0);
			const FVector B(BX * 100.0, BY * 100.0, BZ * 100.0);

			auto CircuitOf = [](UFGPowerConnectionComponent* C) -> UObject*
			{
				UObject* Circ = nullptr;
				if (UFunction* F = C->FindFunction(FName(TEXT("GetPowerCircuit")))) C->ProcessEvent(F, &Circ);
				return Circ;
			};

			FString AInfo, BInfo;
			UFGPowerConnectionComponent* CompA = FindPowerConnectorNear(World, A, RA * 100.0, AInfo);
			UFGPowerConnectionComponent* CompB = FindPowerConnectorNear(World, B, RB * 100.0, BInfo);
			if (!CompA || !CompB)
			{
				Result = FString::Printf(TEXT("{\"error\":\"power connector not found\",\"a\":%s,\"b\":%s}"),
					CompA ? *AInfo : TEXT("null"), CompB ? *BInfo : TEXT("null"));
				return;
			}
			UObject* CircA = CircuitOf(CompA);
			UObject* CircB = CircuitOf(CompB);
			if (CircA && CircA == CircB)
			{
				Result = FString::Printf(TEXT("{\"alreadyConnected\":true,\"a\":%s,\"b\":%s}"), *AInfo, *BInfo);
				return;
			}
			const TSubclassOf<UFGRecipe> LineRecipe = GFairPlay ? RecipeFor(TEXT("Power Line")) : nullptr;
			const double LenCm = FVector::Dist(CompA->GetComponentLocation(), CompB->GetComponentLocation());
			const int32 LineUnits = WireUnits(LenCm);
			if (GFairPlay)
			{
				const double MaxCm = MaxWireCm();
				if (LenCm > MaxCm)
				{
					Result = FString::Printf(TEXT("{\"error\":\"too long\",\"lengthM\":%.1f,\"maxM\":%.0f,\"hint\":\"use wire_chain, which places power poles\"}"),
						LenCm / 100.0, MaxCm / 100.0);
					return;
				}
				const int32 FA = FreeSlots(CompA), FB = FreeSlots(CompB);
				if (FA == 0 || FB == 0)
				{
					Result = FString::Printf(TEXT("{\"error\":\"connector full\",\"a\":%s,\"aFree\":%d,\"b\":%s,\"bFree\":%d,\"hint\":\"wire from a power pole with a free slot, or place one\"}"),
						*AInfo, FA, *BInfo, FB);
					return;
				}
			}
			{
				const FString Block = FairPlayBlock(World, LineRecipe, TEXT("Power Line"), LineUnits);
				if (!Block.IsEmpty()) { Result = Block; return; }
			}

			// Wires have no build-menu recipe: vanilla constructs Build_PowerLine and calls
			// its native Connect() between the two circuit connection components. Do exactly
			// that (the wire hologram path needs real physics snaps we cannot fake reliably).
			TArray<FString> NearW;
			UClass* WireCls = FindClassByPattern(AFGBuildableWire::StaticClass(), TEXT("PowerLine"), NearW);
			if (!WireCls)
			{
				// No wire instance ever built in this save -> class not loaded. Force-load
				// the vanilla blueprint (path from save-format docs).
				WireCls = StaticLoadClass(AFGBuildableWire::StaticClass(), nullptr,
					TEXT("/Game/FactoryGame/Buildable/Factory/PowerLine/Build_PowerLine.Build_PowerLine_C"));
			}
			if (!WireCls)
			{
				Result = TEXT("{\"error\":\"wire class not found\"}");
				return;
			}

			const FVector P0 = CompA->GetComponentLocation();
			const FVector P1 = CompB->GetComponentLocation();
			FTransform WT;
			WT.SetTranslation((P0 + P1) * 0.5);
			WT.SetRotation((P1 - P0).GetSafeNormal().ToOrientationQuat());
			AFGBuildableWire* Wire = World->SpawnActorDeferred<AFGBuildableWire>(WireCls, WT, nullptr, nullptr, ESpawnActorCollisionHandlingMethod::AlwaysSpawn);
			if (!Wire)
			{
				Result = TEXT("{\"error\":\"wire spawn failed\"}");
				return;
			}
			UGameplayStatics::FinishSpawningActor(Wire, WT);
			const bool bConn = Wire->Connect(CompA, CompB);

			UObject* CircA2 = CircuitOf(CompA);
			UObject* CircB2 = CircuitOf(CompB);
			const bool bSame = CircA2 && (CircA2 == CircB2);
			const FVector WL = Wire->GetActorLocation();
			if (!bConn || !bSame)
			{
				// Clean up a dangling wire so we do not litter the world on failure.
				Wire->Destroy();
				Result = FString::Printf(TEXT("{\"error\":\"wire connect failed\",\"connect\":%s,\"sameCircuit\":%s,\"a\":%s,\"b\":%s}"),
					bConn ? TEXT("true") : TEXT("false"), bSame ? TEXT("true") : TEXT("false"), *AInfo, *BInfo);
				return;
			}
			if (!FreeBuilds(World)) ChargePlayer(World, LineRecipe, LineUnits);
			Result = FString::Printf(TEXT("{\"built\":\"Build_PowerLine\",\"at\":{\"x\":%.1f,\"y\":%.1f,\"z\":%.1f},\"sameCircuit\":true,\"a\":%s,\"b\":%s}"),
				WL.X / 100.0, WL.Y / 100.0, WL.Z / 100.0, *AInfo, *BInfo);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolWireChain(const TSharedPtr<FJsonObject>& Args)
	{
		double AX = 0, AY = 0, AZ = 0, BX = 0, BY = 0, BZ = 0, RA = 4.0, RB = 4.0, Spacing = 25.0;
		if (!Args->TryGetNumberField(TEXT("x1"), AX) || !Args->TryGetNumberField(TEXT("y1"), AY) || !Args->TryGetNumberField(TEXT("z1"), AZ) ||
			!Args->TryGetNumberField(TEXT("x2"), BX) || !Args->TryGetNumberField(TEXT("y2"), BY) || !Args->TryGetNumberField(TEXT("z2"), BZ))
			return FMcpToolResult{true, TEXT("{\"error\":\"x1,y1,z1,x2,y2,z2 (meters) required\"}")};
		Args->TryGetNumberField(TEXT("r1"), RA);
		Args->TryGetNumberField(TEXT("r2"), RB);
		Args->TryGetNumberField(TEXT("spacing_m"), Spacing);
		UWorld* World = GetGameWorld();
		if (!World) return FMcpToolResult{true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, AX, AY, AZ, BX, BY, BZ, RA, RB, Spacing, &Result]()
		{
			const FVector A(AX * 100.0, AY * 100.0, AZ * 100.0);
			const FVector B(BX * 100.0, BY * 100.0, BZ * 100.0);
			FString AInfo, BInfo;
			UFGPowerConnectionComponent* CompA = FindPowerConnectorNear(World, A, RA * 100.0, AInfo);
			UFGPowerConnectionComponent* CompB = FindPowerConnectorNear(World, B, RB * 100.0, BInfo);
			if (!CompA || !CompB)
			{
				Result = FString::Printf(TEXT("{\"error\":\"power connector not found\",\"a\":%s,\"b\":%s}"),
					CompA ? *AInfo : TEXT("null"), CompB ? *BInfo : TEXT("null"));
				return;
			}
			TArray<FString> NearNames;
			UClass* PoleCls = FindClassByPattern(AFGBuildablePowerPole::StaticClass(), TEXT("Pole"), NearNames);
			if (!PoleCls)
			{
				static const TCHAR* Paths[] = {
					TEXT("/Game/FactoryGame/Buildable/Factory/PowerPole/PowerPole_01.PowerPole_01_C"),
					TEXT("/Game/FactoryGame/Buildable/Factory/PowerPole/Build_PowerPole.Build_PowerPole_C"),
					TEXT("/Game/FactoryGame/Buildable/Factory/PowerPole/PowerPole1.PowerPole1_C"),
					TEXT("/Game/FactoryGame/Buildable/Factory/PowerPole/SmallPowerPole.SmallPowerPole_C"),
				};
				for (const TCHAR* P : Paths)
				{
					PoleCls = StaticLoadClass(AFGBuildablePowerPole::StaticClass(), nullptr, P);
					if (PoleCls) break;
				}
			}
			if (!PoleCls)
			{
				FString Ns; for (const FString& N : NearNames) Ns += N + TEXT("|");
				Result = FString::Printf(TEXT("{\"error\":\"power pole class not found\",\"near\":\"%s\"}"), *Ns);
				return;
			}
			auto CircuitOf = [](UFGPowerConnectionComponent* C) -> UObject*
			{
				UObject* Circ = nullptr;
				if (UFunction* F = C->FindFunction(FName(TEXT("GetPowerCircuit")))) C->ProcessEvent(F, &Circ);
				return Circ;
			};
			UClass* WireCls = FindClassByPattern(AFGBuildableWire::StaticClass(), TEXT("PowerLine"), NearNames);
			if (!WireCls)
				WireCls = StaticLoadClass(AFGBuildableWire::StaticClass(), nullptr,
					TEXT("/Game/FactoryGame/Buildable/Factory/PowerLine/Build_PowerLine.Build_PowerLine_C"));
			if (!WireCls) { Result = TEXT("{\"error\":\"wire class not found\"}"); return; }
			auto ConnectPair = [&](UFGPowerConnectionComponent* Ca, UFGPowerConnectionComponent* Cb) -> bool
			{
				const FVector P0 = Ca->GetComponentLocation();
				const FVector P1 = Cb->GetComponentLocation();
				FTransform WT;
				WT.SetTranslation((P0 + P1) * 0.5);
				WT.SetRotation((P1 - P0).GetSafeNormal().ToOrientationQuat());
				AFGBuildableWire* Wire = World->SpawnActorDeferred<AFGBuildableWire>(WireCls, WT, nullptr, nullptr, ESpawnActorCollisionHandlingMethod::AlwaysSpawn);
				if (!Wire) return false;
				UGameplayStatics::FinishSpawningActor(Wire, WT);
				if (!Wire->Connect(Ca, Cb)) { Wire->Destroy(); return false; }
				return true;
			};
			const FVector P0 = CompA->GetComponentLocation();
			const FVector P1 = CompB->GetComponentLocation();
			const double Len = FVector::Dist(P0, P1);
			double StepU = FMath::Max(600.0, Spacing * 100.0);
			if (GFairPlay)
			{
				// No span may be longer than the game allows (10% spare for slopes).
				StepU = FMath::Min(StepU, MaxWireCm() * 0.9);
				const int32 FA = FreeSlots(CompA), FB = FreeSlots(CompB);
				if (FA == 0 || FB == 0)
				{
					Result = FString::Printf(TEXT("{\"error\":\"connector full\",\"a\":%s,\"aFree\":%d,\"b\":%s,\"bFree\":%d,\"hint\":\"wire from a power pole with a free slot, or place one\"}"),
						*AInfo, FA, *BInfo, FB);
					return;
				}
			}
			const int32 N = FMath::Max(0, FMath::CeilToInt(Len / StepU) - 1);
			const TSubclassOf<UFGRecipe> PoleRecipe = GFairPlay ? RecipeFor(TEXT("Power Pole Mk.1")) : nullptr;
			const TSubclassOf<UFGRecipe> LineRecipe = GFairPlay ? RecipeFor(TEXT("Power Line")) : nullptr;
			if (N > 0)
			{
				const FString Block = FairPlayBlock(World, PoleRecipe, TEXT("Power Pole Mk.1"), N);
				if (!Block.IsEmpty()) { Result = Block; return; }
			}
			{
				const FString Block = FairPlayBlock(World, LineRecipe, TEXT("Power Line"), WireUnits(Len));
				if (!Block.IsEmpty()) { Result = Block; return; }
			}
			UFGPowerConnectionComponent* Prev = CompA;
			int32 Poles = 0, Wires = 0;
			for (int32 i = 1; i <= N; ++i)
			{
				const double T = (double)i / (double)(N + 1);
				const FVector MP = P0 + (P1 - P0) * T;
				FString TmpInfo;
				UFGPowerConnectionComponent* Cur = FindPowerConnectorNear(World, MP, 400.0, TmpInfo);
				if (Cur && GFairPlay)
				{
					// Reusing a connector on the way needs two free slots (in and out).
					const int32 Fr = FreeSlots(Cur);
					if (Fr >= 0 && Fr < 2) Cur = nullptr;
				}
				if (!Cur)
				{
					FHitResult Hit;
					FCollisionQueryParams Q(SCENE_QUERY_STAT(McpChainZ), false);
					const FVector S(MP.X, MP.Y, MP.Z + 5000.0), E(MP.X, MP.Y, MP.Z - 5000.0);
					double GZ = MP.Z;
					if (World->LineTraceSingleByChannel(Hit, S, E, ECC_WorldStatic, Q)) GZ = Hit.ImpactPoint.Z;
					FTransform PT(FRotator(0.0, (P1 - P0).Rotation().Yaw, 0.0), FVector(MP.X, MP.Y, GZ));
					AFGBuildablePowerPole* Pole = World->SpawnActorDeferred<AFGBuildablePowerPole>(
						PoleCls, PT, nullptr, nullptr, ESpawnActorCollisionHandlingMethod::AlwaysSpawn);
					if (!Pole) { Result = FString::Printf(TEXT("{\"error\":\"pole spawn failed at step %d\"}"), i); return; }
					UGameplayStatics::FinishSpawningActor(Pole, PT);
					Poles++;
					// The new pole's own connector (a nearby full one must not be picked instead).
					TArray<UFGPowerConnectionComponent*> PoleConns;
					Pole->GetComponents<UFGPowerConnectionComponent>(PoleConns);
					Cur = PoleConns.Num() > 0 ? PoleConns[0] : nullptr;
					if (!Cur)
					{
						const FVector Top = Pole->GetActorLocation() + FVector(0, 0, 500.0);
						Cur = FindPowerConnectorNear(World, Top, 900.0, TmpInfo);
					}
					if (!Cur)
					{
						Pole->Destroy();
						Result = FString::Printf(TEXT("{\"error\":\"pole has no connector at step %d\",\"poleClass\":\"%s\"}"), i, *PoleCls->GetName());
						return;
					}
				}
				if (!ConnectPair(Prev, Cur)) { Result = FString::Printf(TEXT("{\"error\":\"wire failed at step %d\"}"), i); return; }
				Wires++;
				Prev = Cur;
			}
			if (!ConnectPair(Prev, CompB)) { Result = TEXT("{\"error\":\"final wire failed\"}"); return; }
			Wires++;
			if (!FreeBuilds(World))
			{
				ChargePlayer(World, PoleRecipe, Poles);
				ChargePlayer(World, LineRecipe, WireUnits(Len));
			}
			const bool bSame = CircuitOf(CompA) && CircuitOf(CompA) == CircuitOf(CompB);
			Result = FString::Printf(TEXT("{\"poles\":%d,\"wires\":%d,\"sameCircuit\":%s,\"poleClass\":\"%s\",\"a\":%s,\"b\":%s}"),
				Poles, Wires, bSame ? TEXT("true") : TEXT("false"), *PoleCls->GetName(), *AInfo, *BInfo);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolPowerCheck(const TSharedPtr<FJsonObject>& Args)
	{
		double NX = 0, NY = 0, Radius = 80.0;
		if (!Args->TryGetNumberField(TEXT("near_x"), NX) || !Args->TryGetNumberField(TEXT("near_y"), NY))
			return FMcpToolResult{false, TEXT("{\"error\":\"near_x,near_y required\"}")};
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		bool bStartArg = false;
		Args->TryGetBoolField(TEXT("start"), bStartArg);
		const double R2 = Radius * 100.0;
		UWorld* World = GetGameWorld();
		if (!World) return FMcpToolResult{false, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, NX, NY, R2, bStartArg, &Result]()
		{
			FString Gens, Comps;
			int32 GenN = 0, CompN = 0;
			auto SocketStr = [](AActor* A) -> FString
			{
				FString S;
				if (!A) return S;
				TArray<UFGPowerConnectionComponent*> PCs;
				A->GetComponents<UFGPowerConnectionComponent>(PCs);
				for (UFGPowerConnectionComponent* PC : PCs)
				{
					if (!PC) continue;
					const FVector PL = PC->GetComponentLocation();
					if (!S.IsEmpty()) S += TEXT(",");
					S += FString::Printf(TEXT("{\"px\":%.2f,\"py\":%.2f,\"pz\":%.2f,\"free\":%d}"), PL.X / 100.0, PL.Y / 100.0, PL.Z / 100.0, FreeSlots(PC));
				}
				return S;
			};
			// Circuits with a generator that can run: a pole on one of these has power.
			TSet<UObject*> LiveCircuits;
			for (TActorIterator<AFGBuildableGenerator> It(World); It; ++It)
			{
				AFGBuildableGenerator* G = *It;
				if (!G || !IsValid(G)) continue;
				bool bCanRun = false;
				if (UFunction* F = G->FindFunction(FName(TEXT("CanStartPowerProduction")))) G->ProcessEvent(F, &bCanRun);
				if (!bCanRun) continue;
				TArray<UFGPowerConnectionComponent*> GCs;
				G->GetComponents<UFGPowerConnectionComponent>(GCs);
				for (UFGPowerConnectionComponent* GC : GCs)
					if (UObject* Circ = CircuitOfConn(GC)) LiveCircuits.Add(Circ);
			}
			TArray<TPair<double, FString>> PoleRows;
			for (TActorIterator<AFGBuildablePowerPole> It(World); It; ++It)
			{
				AFGBuildablePowerPole* Pole = *It;
				if (!Pole || !IsValid(Pole)) continue;
				const FVector L = Pole->GetActorLocation();
				const double DX = L.X - NX * 100.0, DY = L.Y - NY * 100.0;
				const double D2 = DX * DX + DY * DY;
				if (D2 > R2 * R2) continue;
				TArray<UFGPowerConnectionComponent*> PCs;
				Pole->GetComponents<UFGPowerConnectionComponent>(PCs);
				bool bLive = false;
				for (UFGPowerConnectionComponent* PC : PCs)
					if (UObject* Circ = CircuitOfConn(PC)) bLive |= LiveCircuits.Contains(Circ);
				PoleRows.Add({D2, FString::Printf(TEXT("{\"class\":\"%s\",\"x\":%.1f,\"y\":%.1f,\"z\":%.1f,\"powered\":%s,\"sockets\":[%s]}"),
					*Pole->GetClass()->GetName(), L.X / 100.0, L.Y / 100.0, L.Z / 100.0, bLive ? TEXT("true") : TEXT("false"), *SocketStr(Pole))});
			}
			PoleRows.Sort([](const TPair<double, FString>& A, const TPair<double, FString>& B) { return A.Key < B.Key; });
			FString Poles;
			for (int32 i = 0; i < PoleRows.Num() && i < 20; ++i)
			{
				if (!Poles.IsEmpty()) Poles += TEXT(",");
				Poles += PoleRows[i].Value;
			}
			for (TActorIterator<AFGBuildableGenerator> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
				AFGBuildableGenerator* G = *It;
				if (!G || !IsValid(G) || G->IsValidLowLevelFast(true) == false) continue;
				const FVector L = G->GetActorLocation();
				const double DX = L.X - NX * 100.0, DY = L.Y - NY * 100.0;
				if (DX * DX + DY * DY > R2 * R2) continue;
				bool bCan = false; float Cap = -1.f; bool bHasFuel = false; float FuelAmt = -1.f;
				if (UFunction* F = G->FindFunction(FName(TEXT("CanStartPowerProduction")))) G->ProcessEvent(F, &bCan);
				if (UFunction* F2 = G->FindFunction(FName(TEXT("GetPowerProductionCapacity")))) G->ProcessEvent(F2, &Cap);
				if (UFunction* F3 = G->FindFunction(FName(TEXT("HasFuel"))))
				{
					G->ProcessEvent(F3, &bHasFuel);
				}
				else
				{
					bHasFuel = bCan;
				}
				if (UFunction* F4 = G->FindFunction(FName(TEXT("GetFuelAmount")))) G->ProcessEvent(F4, &FuelAmt);
				if (bStartArg)
				{
					if (UFunction* F5 = G->FindFunction(FName(TEXT("Factory_StartPowerProduction")))) G->ProcessEvent(F5, nullptr);
				}
				FString CanStr = bCan ? FString(TEXT("true")) : FString(TEXT("false"));
				FString FuelStr = bHasFuel ? FString(TEXT("true")) : FString(TEXT("false"));
				if (!Gens.IsEmpty()) Gens += TEXT(",");
				Gens += FString::Printf(TEXT("{\"class\":\"%s\",\"x\":%.1f,\"y\":%.1f,\"canStart\":%s,\"capacity\":%.1f,\"hasFuel\":%s,\"fuelAmount\":%.1f,\"sockets\":[%s]}"),
					*G->GetClass()->GetName(), L.X / 100.0, L.Y / 100.0, *CanStr, Cap, *FuelStr, FuelAmt, *SocketStr(G));
				if (++GenN >= 6) break;
			}
			for (TObjectIterator<UFGPowerInfoComponent> It; It; ++It)
			{
				UFGPowerInfoComponent* C = *It;
				if (!C || !IsValid(C) || C->IsValidLowLevelFast(true) == false) continue;
				if (!C || !IsValid(C)) continue;
				AActor* Ow = C->GetOwner();
				if (!Ow || !IsValid(Ow) || Ow->GetWorld() != World) continue;
				const FVector L = Ow->GetActorLocation();
				const double DX = L.X - NX * 100.0, DY = L.Y - NY * 100.0;
				if (DX * DX + DY * DY > R2 * R2) continue;
				float Actual = -1.f, Target = -1.f;
				if (UFunction* F = C->FindFunction(FName(TEXT("GetActualConsumption")))) C->ProcessEvent(F, &Actual);
				if (UFunction* F2 = C->FindFunction(FName(TEXT("GetTargetConsumption")))) C->ProcessEvent(F2, &Target);
				UObject* Circ = nullptr;
				if (UFunction* F3 = C->FindFunction(FName(TEXT("GetPowerCircuit")))) C->ProcessEvent(F3, &Circ);
				if (!Comps.IsEmpty()) Comps += TEXT(",");
				Comps += FString::Printf(TEXT("{\"owner\":\"%s\",\"x\":%.1f,\"y\":%.1f,\"actual\":%.2f,\"target\":%.2f,\"net\":%s,\"sockets\":[%s]}"),
					*Ow->GetClass()->GetName(), L.X / 100.0, L.Y / 100.0, Actual, Target, Circ ? TEXT("true") : TEXT("false"), *SocketStr(Ow));
				if (++CompN >= 30) break;
			}
			Result = FString::Printf(TEXT("{\"generators\":[%s],\"powerConsumers\":[%s],\"powerPoles\":[%s],\"wireMaxM\":%.0f}"),
				*Gens, *Comps, *Poles, MaxWireCm() / 100.0);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolMachineStatus(const TSharedPtr<FJsonObject>& Args)
	{
		double NX = 0, NY = 0, NZ = 0;
		if (!Args->TryGetNumberField(TEXT("near_x"), NX) || !Args->TryGetNumberField(TEXT("near_y"), NY) || !Args->TryGetNumberField(TEXT("near_z"), NZ))
		{
			return {true, TEXT("{\"error\":\"near_x,near_y,near_z (meters) required\"}")};
		}
		double Radius = 50.0;
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		FString ClassFilter;
		Args->TryGetStringField(TEXT("class"), ClassFilter);
		int32 Limit = 15;
		Args->TryGetNumberField(TEXT("limit"), Limit);
		Limit = FMath::Clamp(Limit, 1, 100);

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, NX, NY, NZ, Radius, &ClassFilter, Limit, &Result]()
		{
			const FVector Center(NX * 100.0, NY * 100.0, NZ * 100.0);
			const FString F = LowerUnicode(ClassFilter);
			TArray<TSharedPtr<FJsonValue>> Machines;
			int32 Total = 0;
			// Factories, plus conveyor splitters and mergers (not factories in the game, but a line builder has
			// to find them and their ports afterwards; without them every split line failed "not found").
			for (TActorIterator<AFGBuildable> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
				AFGBuildable* B = *It;
				AFGBuildableFactory* M = Cast<AFGBuildableFactory>(B);
				const FString Cls = B->GetClass()->GetName();
				if (!M && !Cls.Contains(TEXT("ConveyorAttachment"))) continue;
				const FVector Loc = B->GetActorLocation();
				if (FVector::Dist(Loc, Center) > Radius * 100.0) continue;
				if (!F.IsEmpty() && !LowerUnicode(Cls).Contains(F)) continue;
				++Total;
				if (Machines.Num() >= Limit) continue;

				TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
				J->SetStringField(TEXT("class"), Cls);
				J->SetNumberField(TEXT("x"), Loc.X / 100.0);
				J->SetNumberField(TEXT("y"), Loc.Y / 100.0);
				J->SetNumberField(TEXT("z"), Loc.Z / 100.0);
				// Whether it is actually working, so an agent can check its own builds.
				if (M)
				{
					J->SetBoolField(TEXT("producing"), M->IsProducing());
					J->SetNumberField(TEXT("productivity"), FMath::RoundToDouble(M->GetProductivity() * 100.0) / 100.0);
					J->SetBoolField(TEXT("hasPower"), M->HasPower());
					J->SetNumberField(TEXT("clockPercent"), FMath::RoundToDouble(M->GetPendingPotential() * 1000.0) / 10.0);
					if (M->IsProductionPaused()) J->SetBoolField(TEXT("paused"), true);
				}
				if (AFGBuildableStorage* Store = Cast<AFGBuildableStorage>(B))
				{
					TSharedRef<FJsonObject> Held = MakeShared<FJsonObject>();
					if (UFGInventoryComponent* Inv = Store->GetStorageInventory())
					{
						TArray<FInventoryStack> Stacks;
						Inv->GetInventoryStacks(Stacks);
						TMap<FString, int32> Sum;
						for (const FInventoryStack& S : Stacks)
						{
							if (S.HasItems()) Sum.FindOrAdd(ItemName(S.Item.GetItemClass())) += S.NumItems;
						}
						for (const TPair<FString, int32>& P : Sum) Held->SetNumberField(P.Key, P.Value);
					}
					J->SetObjectField(TEXT("storedItems"), Held);
				}

				if (AFGBuildableManufacturer* Manu = Cast<AFGBuildableManufacturer>(B))
				{
					TSubclassOf<UFGRecipe> Recipe = Manu->GetCurrentRecipe();
					const UFGRecipe* RCDO = Recipe ? Recipe.GetDefaultObject() : nullptr;
					if (RCDO)
					{
						TArray<TSharedPtr<FJsonValue>> Prods;
						for (const FItemAmount& P : RCDO->GetProducts())
						{
							TSharedRef<FJsonObject> PJ = MakeShared<FJsonObject>();
							PJ->SetStringField(TEXT("item"), ItemName(P.ItemClass));
							PJ->SetNumberField(TEXT("perCycle"), P.Amount);
							Prods.Add(MakeShared<FJsonValueObject>(PJ));
						}
						J->SetArrayField(TEXT("recipeProducts"), Prods);
					}
					else
					{
						J->SetStringField(TEXT("recipeProducts"), TEXT("none"));
					}
				}

				TArray<TSharedPtr<FJsonValue>> Conns;
				TArray<UFGFactoryConnectionComponent*> CompArray;
				B->GetComponents<UFGFactoryConnectionComponent>(CompArray);
				for (UFGFactoryConnectionComponent* C : CompArray)
				{
					if (!C) continue;
					TSharedRef<FJsonObject> CJ = MakeShared<FJsonObject>();
					CJ->SetStringField(TEXT("dir"), C->GetDirection() == EFactoryConnectionDirection::FCD_INPUT ? TEXT("in") : TEXT("out"));
			CJ->SetNumberField(TEXT("cx"), C->GetComponentLocation().X / 100.0);
			CJ->SetNumberField(TEXT("cy"), C->GetComponentLocation().Y / 100.0);
			CJ->SetNumberField(TEXT("cz"), C->GetComponentLocation().Z / 100.0);
					CJ->SetBoolField(TEXT("connected"), C->IsConnected());
					// peer: the factory at the far end, through any belts and lifts in between (Rusty's tower
					// survey follows a line by this; "everything within 50 m" once took down the Rotor's boxes).
					if (UFGFactoryConnectionComponent* P = C->GetConnection())
					{
						int32 Via = 0;
						while (P && Via < 40)
						{
							AFGBuildableConveyorBase* CB = Cast<AFGBuildableConveyorBase>(P->GetOuterBuildable());
							if (!CB) break;
							UFGFactoryConnectionComponent* Far = (P == CB->GetConnection0()) ? CB->GetConnection1() : CB->GetConnection0();
							P = Far ? Far->GetConnection() : nullptr;
							++Via;
						}
						if (P && P->GetOuterBuildable())
						{
							const FVector PL = P->GetOuterBuildable()->GetActorLocation();
							TSharedRef<FJsonObject> PJ = MakeShared<FJsonObject>();
							PJ->SetStringField(TEXT("class"), P->GetOuterBuildable()->GetClass()->GetName());
							PJ->SetNumberField(TEXT("x"), PL.X / 100.0);
							PJ->SetNumberField(TEXT("y"), PL.Y / 100.0);
							PJ->SetNumberField(TEXT("z"), PL.Z / 100.0);
							PJ->SetNumberField(TEXT("belts"), Via);
							CJ->SetObjectField(TEXT("peer"), PJ);
						}
					}
					if (C->GetDirection() == EFactoryConnectionDirection::FCD_OUTPUT)
					{
						TArray<FInventoryItem> Peeked;
						if (C->Factory_PeekOutput(Peeked) && Peeked.Num() > 0)
						{
							CJ->SetStringField(TEXT("carries"), ItemName(Peeked[0].GetItemClass()));
						}
					}
					Conns.Add(MakeShared<FJsonValueObject>(CJ));
				}
				J->SetArrayField(TEXT("connections"), Conns);

				TArray<TSharedPtr<FJsonValue>> Power;
				TArray<UFGPowerConnectionComponent*> PComps;
				B->GetComponents<UFGPowerConnectionComponent>(PComps);
				for (UFGPowerConnectionComponent* PC : PComps)
				{
					if (!PC) continue;
					TSharedRef<FJsonObject> PJ = MakeShared<FJsonObject>();
					const FVector PL = PC->GetComponentLocation();
					PJ->SetNumberField(TEXT("px"), PL.X / 100.0);
					PJ->SetNumberField(TEXT("py"), PL.Y / 100.0);
					PJ->SetNumberField(TEXT("pz"), PL.Z / 100.0);
					Power.Add(MakeShared<FJsonValueObject>(PJ));
				}
				J->SetArrayField(TEXT("powerSockets"), Power);
				Machines.Add(MakeShared<FJsonValueObject>(J));
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetNumberField(TEXT("totalMachines"), Total);
			// Advanced Game Settings "No Power": machines run without a power network.
			Root->SetBoolField(TEXT("noPower"), ReadBoolProp(World->GetGameState(), TEXT("mCheatNoPower")));
			Root->SetArrayField(TEXT("machines"), Machines);
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	// What the player can do right now: unlocks, inventory, power, and settings that waive rules.
	FMcpToolResult ToolGetProgress(const TSharedPtr<FJsonObject>& Args)
	{
		FString Filter;
		Args->TryGetStringField(TEXT("filter"), Filter);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, &Filter, &Result]()
		{
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetBoolField(TEXT("fairPlay"), GFairPlay.load());

			UObject* GS = World->GetGameState();
			APlayerController* PC = World->GetFirstPlayerController();
			TSharedRef<FJsonObject> Settings = MakeShared<FJsonObject>();
			Settings->SetBoolField(TEXT("noBuildCost"), ReadBoolProp(GS, TEXT("mCheatNoCost")) ||
				ReadBoolProp(PC ? (UObject*)PC->PlayerState : nullptr, TEXT("NoBuildCost")) || FreeBuilds(World));
			Settings->SetBoolField(TEXT("noPower"), ReadBoolProp(GS, TEXT("mCheatNoPower")));
			Root->SetObjectField(TEXT("gameSettings"), Settings);

			AFGSchematicManager* SM = FirstActor<AFGSchematicManager>(World);
			if (FObjectPropertyBase* AP = CastField<FObjectPropertyBase>(FindProp(SM, TEXT("mActiveSchematic"))))
			{
				if (UClass* Active = Cast<UClass>(AP->GetObjectPropertyValue_InContainer(SM)))
				{
					const FString N = ReadTextProp(Active->GetDefaultObject(), TEXT("mDisplayName"));
					Root->SetStringField(TEXT("activeMilestone"), N.IsEmpty() ? Active->GetName() : N);
					// What the milestone costs and what the player has handed in at the HUB so far.
					const TMap<FString, int32> Cost = CallItemAmounts(Active->GetDefaultObject(), TEXT("GetCost"), Active);
					const TMap<FString, int32> Paid = CallItemAmounts(SM, TEXT("GetPaidOffCostFor"), Active);
					TArray<TSharedPtr<FJsonValue>> CostArr;
					for (const TPair<FString, int32>& KV : Cost)
					{
						TSharedRef<FJsonObject> E = MakeShared<FJsonObject>();
						E->SetStringField(TEXT("item"), KV.Key);
						E->SetNumberField(TEXT("need"), KV.Value);
						E->SetNumberField(TEXT("paid"), Paid.Contains(KV.Key) ? Paid[KV.Key] : 0);
						CostArr.Add(MakeShared<FJsonValueObject>(E));
					}
					Root->SetArrayField(TEXT("milestoneCost"), CostArr);
				}
			}

			TArray<UClass*> Avail;
			CallGetClassArray(FirstActor<AFGRecipeManager>(World), TEXT("GetAllAvailableRecipes"), Avail);
			TArray<FString> Buildings, Items;
			const FString F = LowerUnicode(Filter);
			for (UClass* R : Avail)
			{
				const UFGRecipe* CDO = R ? Cast<UFGRecipe>(R->GetDefaultObject()) : nullptr;
				if (!CDO) continue;
				for (const FItemAmount& P : CDO->GetProducts())
				{
					UClass* PCls = P.ItemClass;
					if (!PCls) continue;
					const FString Name = UFGItemDescriptor::GetItemName(PCls).ToString();
					if (Name.IsEmpty() || (!F.IsEmpty() && !LowerUnicode(Name).Contains(F))) continue;
					if (PCls->IsChildOf(UFGBuildDescriptor::StaticClass())) Buildings.AddUnique(Name);
					else Items.AddUnique(Name);
				}
			}
			Buildings.Sort();
			Items.Sort();
			auto ToArr = [](const TArray<FString>& L, int32 Max)
			{
				TArray<TSharedPtr<FJsonValue>> A;
				for (int32 i = 0; i < L.Num() && i < Max; ++i) A.Add(MakeShared<FJsonValueString>(L[i]));
				return A;
			};
			Root->SetArrayField(TEXT("unlockedBuildings"), ToArr(Buildings, 200));
			Root->SetArrayField(TEXT("unlockedItemRecipes"), ToArr(Items, 200));

			TSharedRef<FJsonObject> InvJ = MakeShared<FJsonObject>();
			if (UFGInventoryComponent* Inv = PlayerInventory(World))
			{
				TArray<FInventoryStack> Stacks;
				Inv->GetInventoryStacks(Stacks);
				TMap<FString, int32> Sum;
				for (const FInventoryStack& S : Stacks)
				{
					if (S.HasItems()) Sum.FindOrAdd(ItemName(S.Item.GetItemClass())) += S.NumItems;
				}
				for (const TPair<FString, int32>& P : Sum) InvJ->SetNumberField(P.Key, P.Value);
			}
			Root->SetObjectField(TEXT("inventory"), InvJ);

			int32 Gens = 0, Running = 0;
			double CapMW = 0, UseMW = 0;
			for (TActorIterator<AFGBuildableGenerator> It(World); It; ++It)
			{
				AFGBuildableGenerator* G = *It;
				if (!G || !IsValid(G)) continue;
				bool bCan = false; float Cap = 0.f;
				if (UFunction* Fn = G->FindFunction(FName(TEXT("CanStartPowerProduction")))) G->ProcessEvent(Fn, &bCan);
				if (UFunction* Fn = G->FindFunction(FName(TEXT("GetPowerProductionCapacity")))) G->ProcessEvent(Fn, &Cap);
				++Gens;
				if (bCan) { ++Running; CapMW += FMath::Max(0.f, Cap); }
			}
			for (TObjectIterator<UFGPowerInfoComponent> It; It; ++It)
			{
				UFGPowerInfoComponent* C = *It;
				if (!C || !IsValid(C) || !C->GetOwner() || C->GetOwner()->GetWorld() != World) continue;
				float Actual = 0.f;
				if (UFunction* Fn = C->FindFunction(FName(TEXT("GetActualConsumption")))) C->ProcessEvent(Fn, &Actual);
				if (Actual > 0.f) UseMW += Actual;
			}
			TSharedRef<FJsonObject> Pw = MakeShared<FJsonObject>();
			Pw->SetNumberField(TEXT("generators"), Gens);
			Pw->SetNumberField(TEXT("running"), Running);
			Pw->SetNumberField(TEXT("availableMW"), FMath::RoundToDouble(CapMW * 10.0) / 10.0);
			Pw->SetNumberField(TEXT("usedMW"), FMath::RoundToDouble(UseMW * 10.0) / 10.0);
			Root->SetObjectField(TEXT("power"), Pw);
			// Space Elevator: what the phase it is working toward still needs.
			if (AFGGamePhaseManager* PM = AFGGamePhaseManager::Get(World))
			{
				TSharedRef<FJsonObject> El = MakeShared<FJsonObject>();
				El->SetNumberField(TEXT("phase"), PM->GetGamePhaseIndexFromGamePhase(PM->GetCurrentGamePhase()));
				El->SetBoolField(TEXT("hasTarget"), PM->GetTargetGamePhase() != nullptr);
				TArray<FRemainingPhaseCost> Rem;
				PM->GetRemainingPhaseCosts(Rem);
				TArray<TSharedPtr<FJsonValue>> Arr;
				for (const FRemainingPhaseCost& C : Rem)
				{
					if (!C.ItemClass) continue;
					TSharedRef<FJsonObject> O = MakeShared<FJsonObject>();
					O->SetStringField(TEXT("item"), UFGItemDescriptor::GetItemName(C.ItemClass).ToString());
					O->SetNumberField(TEXT("need"), C.TotalCost);
					O->SetNumberField(TEXT("paid"), C.TotalCost - C.RemainingCost);
					Arr.Add(MakeShared<FJsonValueObject>(O));
				}
				El->SetArrayField(TEXT("cost"), Arr);
				Root->SetObjectField(TEXT("elevator"), El);
			}
			Result = FinishJson(Root);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	// Tell the player something in game: a pop-up (needs an OK click) and/or a chat line.
	// ---- Early game help: the bot works near the player and at the player's pace.
	constexpr double kNearPlayerCm = 10000.0;   // 100 m: a Crafting Bench or Equipment Workshop for hand crafting
	constexpr double kCollectCm = 30000.0;      // 300 m (Steve): hand mining and portable miners
	constexpr float kHandMineSeconds = 1.0f;    // one mining action, about the player's own pace

	// One job for the player's "hands" at a time, like a player: mining or crafting.
	struct FHandJob
	{
		FString Kind, What;
		int32 Done = 0, Total = 0, Gained = 0;
		FString Stopped;  // why it ended early, if it did
		double Started = 0, SecondsEach = 0;
		FTimerHandle Timer;
		bool bRunning = false;
	};
	FHandJob GHand;

	AFGCharacterPlayer* PlayerChar(UWorld* World)
	{
		APlayerController* PC = World ? World->GetFirstPlayerController() : nullptr;
		return PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
	}

	void HandStatusJson(TSharedRef<FJsonObject> J, UWorld* World)
	{
		TSharedRef<FJsonObject> H = MakeShared<FJsonObject>();
		H->SetBoolField(TEXT("running"), GHand.bRunning);
		if (!GHand.Kind.IsEmpty())
		{
			H->SetStringField(TEXT("job"), GHand.Kind);
			H->SetStringField(TEXT("what"), GHand.What);
			H->SetNumberField(TEXT("done"), GHand.Done);
			H->SetNumberField(TEXT("total"), GHand.Total);
			H->SetNumberField(TEXT("gained"), GHand.Gained);
			if (GHand.bRunning && World)
				H->SetNumberField(TEXT("secondsLeft"), FMath::RoundToInt((GHand.Total - GHand.Done) * GHand.SecondsEach));
			if (!GHand.Stopped.IsEmpty()) H->SetStringField(TEXT("stopped"), GHand.Stopped);
		}
		J->SetObjectField(TEXT("hands"), H);
	}

	void StopHands(UWorld* World, const FString& Why)
	{
		if (World) World->GetTimerManager().ClearTimer(GHand.Timer);
		GHand.bRunning = false;
		if (!Why.IsEmpty()) GHand.Stopped = Why;
	}

	FString ResName(AFGResourceNodeBase* N)
	{
		TSubclassOf<UFGResourceDescriptor> R = N ? N->GetResourceClass() : nullptr;
		return R ? ItemName(R) : FString(TEXT("?"));
	}

	// Nearest resource node to the player within 300 m, optionally of one resource, optionally near a spot.
	AFGResourceNode* NodeNearPlayer(UWorld* World, const FString& Resource, const FVector* Spot, bool bFreeOnly,
		bool bSolidOnly, FString& Err)
	{
		AFGCharacterPlayer* Char = PlayerChar(World);
		if (!Char) { Err = TEXT("no player"); return nullptr; }
		const FVector P = Char->GetActorLocation();
		const FVector Ref = Spot ? *Spot : P;
		AFGResourceNode* Best = nullptr;
		double BestD = 1e18;
		for (TActorIterator<AFGResourceNode> It(World); It; ++It)
		{
			AFGResourceNode* N = *It;
			if (!IsValid(N)) continue;
			if (FVector::Dist2D(N->GetActorLocation(), P) > kCollectCm) continue;
			TSubclassOf<UFGResourceDescriptor> R = N->GetResourceClass();
			if (!R) continue;
			if (bSolidOnly && UFGItemDescriptor::GetForm(R) != EResourceForm::RF_SOLID) continue;
			if (!Resource.IsEmpty() && !ItemName(R).Contains(Resource, ESearchCase::IgnoreCase)) continue;
			if (bFreeOnly && N->IsOccupied()) continue;
			const double D = FVector::DistSquared2D(N->GetActorLocation(), Ref);
			if (D < BestD) { BestD = D; Best = N; }
		}
		if (!Best)
			Err = FString::Printf(TEXT("no free %s node within 300 m of the player"), Resource.IsEmpty() ? TEXT("solid") : *Resource);
		return Best;
	}

	bool IsHandCraftable(TSubclassOf<UFGRecipe> R, bool& bWorkshop)
	{
		bWorkshop = false;
		bool bBench = false;
		for (TSubclassOf<UObject> C : UFGRecipe::GetProducedIn(R))
		{
			const FString N = C ? C->GetName() : FString();
			if (N.Contains(TEXT("WorkBench"))) bBench = true;
			else if (N.Contains(TEXT("Workshop"))) bWorkshop = true;
		}
		return bBench || bWorkshop;
	}

	// A Crafting Bench (or Equipment Workshop) built within 100 m of the player.
	AActor* BenchNearPlayer(UWorld* World, bool bWorkshop)
	{
		AFGCharacterPlayer* Char = PlayerChar(World);
		if (!Char) return nullptr;
		for (TActorIterator<AFGBuildable> It(World); It; ++It)
		{
			const FString N = It->GetClass()->GetName();
			const bool bMatch = bWorkshop ? N.Contains(TEXT("Workshop")) : N.Contains(TEXT("WorkBench"));
			if (bMatch && FVector::Dist(It->GetActorLocation(), Char->GetActorLocation()) <= kNearPlayerCm) return *It;
		}
		return nullptr;
	}

	// The item recipe a hand-craft query means: products match by display name, unlocked, made at a bench.
	TSubclassOf<UFGRecipe> HandRecipeFor(UWorld* World, const FString& Query, bool& bWorkshop, FString& Err)
	{
		TSubclassOf<UFGRecipe> Best = nullptr;
		FString Locked;
		for (TObjectIterator<UClass> It; It; ++It)
		{
			UClass* C = *It;
			if (!C->IsChildOf(UFGRecipe::StaticClass()) || C->HasAnyClassFlags(CLASS_Abstract)) continue;
			TSubclassOf<UFGRecipe> R = C;
			bool bW = false;
			if (!IsHandCraftable(R, bW)) continue;
			const TArray<FItemAmount> Prods = UFGRecipe::GetProducts(R);
			if (Prods.IsEmpty() || !Prods[0].ItemClass) continue;
			if (ItemName(Prods[0].ItemClass).Equals(Query, ESearchCase::IgnoreCase))
			{
				if (!IsRecipeUnlocked(World, R)) { Locked = UnlockedBy(World, C); continue; }
				// Prefer the standard recipe over alternates.
				if (!Best || !C->GetName().Contains(TEXT("Alternate"))) { Best = R; bWorkshop = bW; }
			}
		}
		if (!Best)
			Err = Locked.IsEmpty() ? FString::Printf(TEXT("no hand-craft recipe makes '%s'"), *Query)
				: FString::Printf(TEXT("'%s' is locked (%s)"), *Query, *Locked);
		return Best;
	}

	// A part's recipe (Cable, Iron Plate, ...) for the To Do list: any unlocked recipe whose first product is
	// the item, standard before alternates. Buildings go through RecipeFor instead.
	TSubclassOf<UFGRecipe> ItemRecipeFor(UWorld* World, const FString& Query)
	{
		TSubclassOf<UFGRecipe> Best = nullptr;
		for (TObjectIterator<UClass> It; It; ++It)
		{
			UClass* C = *It;
			if (!C->IsChildOf(UFGRecipe::StaticClass()) || C->HasAnyClassFlags(CLASS_Abstract)) continue;
			TSubclassOf<UFGRecipe> R = C;
			if (UFGRecipe::GetProducedIn(R).IsEmpty()) continue;
			const TArray<FItemAmount> Prods = UFGRecipe::GetProducts(R);
			if (Prods.IsEmpty() || !Prods[0].ItemClass || !ItemName(Prods[0].ItemClass).Equals(Query, ESearchCase::IgnoreCase)) continue;
			if (!IsRecipeUnlocked(World, R)) continue;
			if (!Best || !C->GetName().Contains(TEXT("Alternate"))) Best = R;
		}
		return Best;
	}

	// ---- In-game chat, read and write (the crew takes orders from chat). The game's messages have no
	// ids, so the mod numbers them as it first sees them (by server time stamp); poll every few seconds.
	// Epoch: a new one each time the world changes (a save is loaded). Timestamps start over then, so they are
	// only compared within one epoch (after a reload Steve's messages were skipped as "older than seen").
	struct FSeenChat { int32 Id; float Ts; FString Sender, Text, Type; double WorldTime; int32 Epoch; };
	TArray<FSeenChat> GChatLog;
	int32 GChatNextId = 1;
	int32 GChatEpoch = 0;
	TWeakObjectPtr<UWorld> GChatWorld;

	void PollChat(UWorld* World)
	{
		AFGChatManager* CM = FirstActor<AFGChatManager>(World);
		if (!CM) return;
		if (GChatWorld.Get() != World)
		{
			GChatWorld = World;
			++GChatEpoch;
		}
		TArray<FChatMessageStruct> Msgs;
		CM->GetReceivedChatMessages(Msgs);
		float LastTs = -1.f;
		for (int32 i = GChatLog.Num() - 1; i >= 0; --i)
			if (GChatLog[i].Epoch == GChatEpoch) { LastTs = GChatLog[i].Ts; break; }
		for (const FChatMessageStruct& M : Msgs)
		{
			if (M.ServerTimeStamp < LastTs) continue;
			const FString Sender = M.MessageSender.ToString(), Text = M.MessageText.ToString();
			bool bSeen = false;
			for (int32 i = GChatLog.Num() - 1; i >= 0 && GChatLog[i].Epoch == GChatEpoch && GChatLog[i].Ts >= M.ServerTimeStamp; --i)
				if (GChatLog[i].Ts == M.ServerTimeStamp && GChatLog[i].Text == Text && GChatLog[i].Sender == Sender) { bSeen = true; break; }
			if (bSeen) continue;
			FString Type = TEXT("system");
			if (M.MessageType == EFGChatMessageType::CMT_PlayerMessage) Type = TEXT("player");
			else if (M.MessageType == EFGChatMessageType::CMT_AdaMessage) Type = TEXT("ada");
			else if (M.MessageType == EFGChatMessageType::CMT_CustomMessage) Type = TEXT("custom");
			GChatLog.Add({GChatNextId++, M.ServerTimeStamp, Sender, Text, Type, World->GetTimeSeconds(), GChatEpoch});
		}
		if (GChatLog.Num() > 500) GChatLog.RemoveAt(0, GChatLog.Num() - 500);
	}

	FMcpToolResult ToolGetChatMessages(const TSharedPtr<FJsonObject>& Args)
	{
		double SinceD = 0, LimitD = 50;
		Args->TryGetNumberField(TEXT("since_id"), SinceD);
		Args->TryGetNumberField(TEXT("limit"), LimitD);
		const int32 Since = (int32)SinceD, Limit = FMath::Clamp((int32)LimitD, 1, 500);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&]()
		{
			PollChat(World);
			TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
			TArray<TSharedPtr<FJsonValue>> L;
			for (const FSeenChat& C : GChatLog)
			{
				if (C.Id <= Since) continue;
				if (L.Num() >= Limit) break;
				TSharedRef<FJsonObject> E = MakeShared<FJsonObject>();
				E->SetNumberField(TEXT("id"), C.Id);
				E->SetStringField(TEXT("sender"), C.Sender);
				E->SetStringField(TEXT("text"), C.Text);
				E->SetStringField(TEXT("type"), C.Type);
				E->SetNumberField(TEXT("worldTimeSeconds"), FMath::RoundToInt(C.WorldTime));
				L.Add(MakeShared<FJsonValueObject>(E));
			}
			J->SetArrayField(TEXT("messages"), L);
			J->SetNumberField(TEXT("lastId"), GChatLog.Num() ? GChatLog.Last().Id : 0);
			Result = FinishJson(J);
		});
		return {Result.IsEmpty(), Result.IsEmpty() ? TEXT("{\"error\":\"game thread timeout\"}") : Result};
	}

	FMcpToolResult ToolSendChatMessage(const TSharedPtr<FJsonObject>& Args)
	{
		FString Sender = TEXT("Bot"), Text;
		Args->TryGetStringField(TEXT("sender"), Sender);
		Args->TryGetStringField(TEXT("text"), Text);
		Text = Text.Replace(TEXT("\n"), TEXT(" ")).TrimStartAndEnd().Left(500);
		Sender = Sender.Left(40);
		if (Text.IsEmpty()) return {true, TEXT("{\"error\":\"empty message\"}")};
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		bool bSent = false;
		RunOnGameThread([&]()
		{
			if (AFGChatManager* CM = FirstActor<AFGChatManager>(World))
			{
				PollChat(World);  // number older messages first, so this one gets the next id
				FChatMessageStruct Msg;
				Msg.MessageText = FText::FromString(Text);
				Msg.MessageType = EFGChatMessageType::CMT_CustomMessage;
				Msg.MessageSender = FText::FromString(Sender);
				Msg.MessageSenderColor = FLinearColor(1.f, 0.55f, 0.1f);
				CM->BroadcastChatMessage(Msg, nullptr);
				bSent = true;
			}
		});
		return bSent ? FMcpToolResult{false, TEXT("{\"sent\":true}")} : FMcpToolResult{true, TEXT("{\"error\":\"no chat manager\"}")};
	}

	FMcpToolResult ToolHands(const TSharedPtr<FJsonObject>& Args)
	{
		FString Action = TEXT("status"), What, Resource;
		Args->TryGetStringField(TEXT("action"), Action);
		Args->TryGetStringField(TEXT("item"), What);
		Args->TryGetStringField(TEXT("resource"), Resource);
		Action = Action.ToLower();
		int32 Count = 0;
		double Num = 0;
		if (Args->TryGetNumberField(TEXT("count"), Num)) Count = FMath::Clamp((int32)Num, 1, 200);
		double NX = 0, NY = 0;
		const bool bSpot = Args->TryGetNumberField(TEXT("near_x"), NX) && Args->TryGetNumberField(TEXT("near_y"), NY);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&]()
		{
			TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
			auto Fail = [&](const FString& E) { J->SetStringField(TEXT("error"), E); HandStatusJson(J, World); Result = FinishJson(J); };
			if (Action == TEXT("status")) { HandStatusJson(J, World); Result = FinishJson(J); return; }
			if (Action == TEXT("stop")) { StopHands(World, GHand.bRunning ? TEXT("stopped on request") : FString()); HandStatusJson(J, World); Result = FinishJson(J); return; }
			if (Action != TEXT("mine") && Action != TEXT("craft")) { Fail(TEXT("action must be mine, craft, status or stop")); return; }
			if (GHand.bRunning) { Fail(TEXT("busy: one hand job at a time (status shows it; stop ends it)")); return; }
			AFGCharacterPlayer* Char = PlayerChar(World);
			UFGInventoryComponent* Inv = Char ? Char->GetInventory() : nullptr;
			if (!Inv) { Fail(TEXT("no player inventory")); return; }
			TWeakObjectPtr<UWorld> WW(World);
			TWeakObjectPtr<AFGCharacterPlayer> WC(Char);

			if (Action == TEXT("mine"))
			{
				const FVector Spot(NX * 100.0, NY * 100.0, 0);
				FString Err;
				AFGResourceNode* N = NodeNearPlayer(World, Resource, bSpot ? &Spot : nullptr, true, true, Err);
				if (!N) { Fail(Err); return; }
				GHand = FHandJob();
				GHand.Kind = TEXT("mine"); GHand.What = ResName(N);
				GHand.Total = Count > 0 ? Count : 20; GHand.SecondsEach = kHandMineSeconds;
				GHand.Started = World->GetTimeSeconds(); GHand.bRunning = true;
				TWeakObjectPtr<AFGResourceNode> WN(N);
				TSubclassOf<UFGResourceDescriptor> Res = N->GetResourceClass();
				World->GetTimerManager().SetTimer(GHand.Timer, FTimerDelegate::CreateLambda([WW, WC, WN, Res]()
				{
					UWorld* W = WW.Get();
					AFGCharacterPlayer* C = WC.Get();
					AFGResourceNode* Node = WN.Get();
					if (!W || !C || !Node || !C->GetInventory()) { StopHands(W, TEXT("player or node gone")); return; }
					if (FVector::Dist2D(Node->GetActorLocation(), C->GetActorLocation()) > kCollectCm) { StopHands(W, TEXT("player moved more than 300 m away")); return; }
					const int32 Before = C->GetInventory()->GetNumItems(Res);
					Node->ExtractResourceAndGiveToPlayer(C, 1);  // the game's own hand mining
					const int32 Got = C->GetInventory()->GetNumItems(Res) - Before;
					if (Got <= 0) { StopHands(W, TEXT("inventory full")); return; }
					GHand.Gained += Got;
					if (++GHand.Done >= GHand.Total) StopHands(W, FString());
				}), kHandMineSeconds, true);
				J->SetStringField(TEXT("started"), FString::Printf(TEXT("hand mining %s"), *GHand.What));
				J->SetNumberField(TEXT("nodeX"), FMath::RoundToInt(N->GetActorLocation().X / 100.0));
				J->SetNumberField(TEXT("nodeY"), FMath::RoundToInt(N->GetActorLocation().Y / 100.0));
				HandStatusJson(J, World);
				Result = FinishJson(J);
				return;
			}

			// craft
			if (What.IsEmpty()) { Fail(TEXT("item required, e.g. Iron Plate")); return; }
			bool bWorkshop = false;
			FString Err;
			TSubclassOf<UFGRecipe> R = HandRecipeFor(World, What, bWorkshop, Err);
			if (!R) { Fail(Err); return; }
			if (!BenchNearPlayer(World, bWorkshop))
			{
				Fail(bWorkshop ? TEXT("needs an Equipment Workshop built within 100 m of the player")
					: TEXT("needs a Crafting Bench built within 100 m of the player"));
				return;
			}
			const int32 Crafts = Count > 0 ? Count : 1;
			TArray<TSharedPtr<FJsonValue>> Miss = MissingItems(World, R, 1);
			if (Miss.Num() > 0) { J->SetArrayField(TEXT("missing"), Miss); Fail(TEXT("not enough materials for even one craft")); return; }
			const float Each = FMath::Max(0.5f, UFGRecipe::GetManualManufacturingDuration(R));
			const TArray<FItemAmount> Prods = UFGRecipe::GetProducts(R);
			GHand = FHandJob();
			GHand.Kind = TEXT("craft"); GHand.What = ItemName(Prods[0].ItemClass);
			GHand.Total = Crafts; GHand.SecondsEach = Each;
			GHand.Started = World->GetTimeSeconds(); GHand.bRunning = true;
			World->GetTimerManager().SetTimer(GHand.Timer, FTimerDelegate::CreateLambda([WW, WC, R]()
			{
				UWorld* W = WW.Get();
				AFGCharacterPlayer* C = WC.Get();
				UFGInventoryComponent* I = C ? C->GetInventory() : nullptr;
				if (!W || !I) { StopHands(W, TEXT("player gone")); return; }
				if (MissingItems(W, R, 1).Num() > 0) { StopHands(W, TEXT("ran out of ingredients")); return; }
				TArray<FInventoryStack> Out;
				for (const FItemAmount& P : UFGRecipe::GetProducts(R)) Out.Add(FInventoryStack(P.Amount, P.ItemClass));
				if (!I->HasEnoughSpaceForStacks(Out)) { StopHands(W, TEXT("inventory full")); return; }
				ChargePlayer(W, R, 1);
				for (const FInventoryStack& S : Out) { I->AddStack(S, true); GHand.Gained += S.NumItems; }
				if (++GHand.Done >= GHand.Total) StopHands(W, FString());
			}), Each, true);
			J->SetStringField(TEXT("started"), FString::Printf(TEXT("hand crafting %d x %s"), Crafts, *GHand.What));
			HandStatusJson(J, World);
			Result = FinishJson(J);
		});
		return {Result.Contains(TEXT("\"error\"")), Result};
	}

	// Put the player's backpack into storage containers, like shift-clicking stacks across: containers that already
	// hold the item first, then the nearest ones. Equipment and hand slots stay with the player.
	FMcpToolResult ToolStash(const TSharedPtr<FJsonObject>& Args)
	{
		double NX = 0, NY = 0, NZ = 0, Radius = 30.0;
		const bool bAt = Args->TryGetNumberField(TEXT("near_x"), NX) && Args->TryGetNumberField(TEXT("near_y"), NY)
			&& Args->TryGetNumberField(TEXT("near_z"), NZ);
		Args->TryGetNumberField(TEXT("radius_m"), Radius);
		Radius = FMath::Clamp(Radius, 1.0, 300.0);
		// take: [{item, count}] moves the other way, from the containers into the player's inventory.
		TArray<TPair<FString, int32>> Take;
		const TArray<TSharedPtr<FJsonValue>>* TakeArr = nullptr;
		if (Args->TryGetArrayField(TEXT("take"), TakeArr))
		{
			for (const TSharedPtr<FJsonValue>& V : *TakeArr)
			{
				const TSharedPtr<FJsonObject>* O = nullptr;
				if (!V->TryGetObject(O) || !O) continue;
				FString It; double N = 0;
				(*O)->TryGetStringField(TEXT("item"), It);
				(*O)->TryGetNumberField(TEXT("count"), N);
				if (!It.IsEmpty() && N > 0) Take.Add(TPair<FString, int32>(It, (int32)N));
			}
		}
		TSet<FString> Keep;
		const TArray<TSharedPtr<FJsonValue>>* KeepArr = nullptr;
		if (Args->TryGetArrayField(TEXT("keep"), KeepArr))
		{
			for (const TSharedPtr<FJsonValue>& V : *KeepArr) Keep.Add(V->AsString().ToLower());
		}
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&]()
		{
			AFGCharacterPlayer* Char = PlayerChar(World);
			UFGInventoryComponent* Inv = Char ? Char->GetInventory() : nullptr;
			if (!Inv) { Result = TEXT("{\"error\":\"no player inventory\"}"); return; }
			const FVector C = bAt ? FVector(NX * 100.0, NY * 100.0, NZ * 100.0) : Char->GetActorLocation();
			struct FStashBox { AFGBuildableStorage* S; UFGInventoryComponent* I; double D; };
			TArray<FStashBox> Boxes;
			for (TActorIterator<AFGBuildableStorage> It(World); It; ++It)
			{
				if (!*It || !IsValid(*It)) continue;
				const double D = FVector::Dist(It->GetActorLocation(), C);
				if (D > Radius * 100.0) continue;
				// The container's own storage, read by reflection (GetStorageInventory() AVs with drifted headers);
				// else its biggest inventory (the first component found can be a 0-slot helper).
				UFGInventoryComponent* Box = nullptr;
				if (FObjectProperty* P = FindFProperty<FObjectProperty>((*It)->GetClass(), TEXT("mStorageInventory")))
				{
					Box = Cast<UFGInventoryComponent>(P->GetObjectPropertyValue_InContainer(*It));
				}
				if (!Box)
				{
					TArray<UFGInventoryComponent*> Invs;
					(*It)->GetComponents<UFGInventoryComponent>(Invs);
					for (UFGInventoryComponent* I : Invs)
						if (I && I != Inv && (!Box || I->GetSizeLinear() > Box->GetSizeLinear())) Box = I;
				}
				if (Box && Box != Inv && Box->GetSizeLinear() > 0) Boxes.Add({*It, Box, D});
			}
			if (Boxes.Num() == 0)
			{
				Result = FString::Printf(TEXT("{\"error\":\"no storage container within %.0f m\"}"), Radius);
				return;
			}
			Boxes.Sort([](const FStashBox& A, const FStashBox& B) { return A.D < B.D; });
			if (Take.Num() > 0)
			{
				TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
				TSharedRef<FJsonObject> Got = MakeShared<FJsonObject>(), Short = MakeShared<FJsonObject>();
				bool bFull = false;
				for (const TPair<FString, int32>& T : Take)
				{
					TArray<FString> NearNames;
					TSubclassOf<UFGItemDescriptor> Cls = FindItemDescriptor(T.Key, NearNames);
					if (!Cls) { Short->SetNumberField(T.Key, T.Value); continue; }
					int32 Want = T.Value, Have = 0;
					for (FStashBox& B : Boxes)
					{
						if (Want <= 0) break;
						const int32 InBox = B.I->GetNumItems(Cls);
						if (InBox <= 0) continue;
						const int32 Added = Inv->AddStack(FInventoryStack(FMath::Min(Want, InBox), Cls), true);
						if (Added > 0) { B.I->Remove(Cls, Added); Want -= Added; Have += Added; }
						if (Added < FMath::Min(Want + Added, InBox)) { bFull = true; break; }
					}
					const FString Name = ItemName(Cls);
					if (Have > 0) Got->SetNumberField(Name, Have);
					if (Want > 0) Short->SetNumberField(Name, Want);
				}
				J->SetObjectField(TEXT("taken"), Got);
				J->SetObjectField(TEXT("short"), Short);
				J->SetNumberField(TEXT("storagesNear"), Boxes.Num());
				if (bFull) J->SetStringField(TEXT("note"), TEXT("the player's inventory is full"));
				Result = FinishJson(J);
				return;
			}
			TMap<FString, int32> Moved, Left;
			TSet<AFGBuildableStorage*> Used;
			for (int32 i = 0; i < Inv->GetSizeLinear(); ++i)
			{
				FInventoryStack S;
				if (!Inv->GetStackFromIndex(i, S) || !S.HasItems()) continue;
				const FString Name = ItemName(S.Item.GetItemClass());
				if (Keep.Contains(Name.ToLower())) continue;
				int32 Rest = S.NumItems;
				for (int32 Pass = 0; Pass < 2 && Rest > 0; ++Pass)  // pass 0: boxes already holding it
				{
					for (FStashBox& B : Boxes)
					{
						if (Rest <= 0) break;
						if (Pass == 0 && B.I->GetNumItems(S.Item.GetItemClass()) == 0) continue;
						FInventoryStack Part = S;
						Part.NumItems = Rest;
						const int32 Added = B.I->AddStack(Part, true);
						if (Added > 0)
						{
							Inv->RemoveFromIndex(i, Added);
							Rest -= Added;
							Moved.FindOrAdd(Name) += Added;
							Used.Add(B.S);
						}
					}
				}
				if (Rest > 0) Left.FindOrAdd(Name) += Rest;
			}
			TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
			TSharedRef<FJsonObject> M = MakeShared<FJsonObject>(), L = MakeShared<FJsonObject>();
			for (const TPair<FString, int32>& KV : Moved) M->SetNumberField(KV.Key, KV.Value);
			for (const TPair<FString, int32>& KV : Left) L->SetNumberField(KV.Key, KV.Value);
			J->SetObjectField(TEXT("moved"), M);
			J->SetObjectField(TEXT("left"), L);
			J->SetNumberField(TEXT("storagesUsed"), Used.Num());
			J->SetNumberField(TEXT("storagesNear"), Boxes.Num());
			if (Left.Num() > 0) J->SetStringField(TEXT("note"), TEXT("the containers are full; the rest stayed with the player"));
			Result = FinishJson(J);
		});
		return {Result.Contains(TEXT("\"error\"")), Result};
	}

	// Milestones (HUB tiers) with their costs and whether they're done, read by reflection like get_progress.
	FMcpToolResult ToolMilestones(const TSharedPtr<FJsonObject>& Args)
	{
		int32 Tier = -1;
		Args->TryGetNumberField(TEXT("tier"), Tier);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&]()
		{
			AFGSchematicManager* SM = FirstActor<AFGSchematicManager>(World);
			if (!SM) { Result = TEXT("{\"error\":\"no schematic manager\"}"); return; }
			TArray<UClass*> All;
			CallGetClassArray(SM, TEXT("GetAllSchematics"), All);
			TArray<TSharedPtr<FJsonValue>> Out;
			for (UClass* S : All)
			{
				UObject* CDO = S ? S->GetDefaultObject() : nullptr;
				if (!CDO) continue;
				int64 Type = -1;
				FProperty* TypeProp = FindProp(CDO, TEXT("mType"));
				if (FByteProperty* TypeP = CastField<FByteProperty>(TypeProp)) Type = TypeP->GetPropertyValue_InContainer(CDO);
				else if (FEnumProperty* TypeE = CastField<FEnumProperty>(TypeProp))
					Type = TypeE->GetUnderlyingProperty()->GetSignedIntPropertyValue(TypeE->ContainerPtrToValuePtr<void>(CDO));
				if (Type != (int64)ESchematicType::EST_Milestone) continue;
				int32 T = -1;
				if (FIntProperty* TP = CastField<FIntProperty>(FindProp(CDO, TEXT("mTechTier")))) T = TP->GetPropertyValue_InContainer(CDO);
				if (Tier >= 0 && T != Tier) continue;
				TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
				const FString N = ReadTextProp(CDO, TEXT("mDisplayName"));
				J->SetStringField(TEXT("name"), N.IsEmpty() ? S->GetName() : N);
				J->SetNumberField(TEXT("tier"), T);
				J->SetBoolField(TEXT("done"), CallBoolWithClassArg(SM, TEXT("IsSchematicPurchased"), S, false));
				const TMap<FString, int32> Cost = CallItemAmounts(CDO, TEXT("GetCost"), S);
				const TMap<FString, int32> Paid = CallItemAmounts(SM, TEXT("GetPaidOffCostFor"), S);
				TArray<TSharedPtr<FJsonValue>> CA;
				for (const TPair<FString, int32>& KV : Cost)
				{
					TSharedRef<FJsonObject> E = MakeShared<FJsonObject>();
					E->SetStringField(TEXT("item"), KV.Key);
					E->SetNumberField(TEXT("need"), KV.Value);
					E->SetNumberField(TEXT("paid"), Paid.Contains(KV.Key) ? Paid[KV.Key] : 0);
					CA.Add(MakeShared<FJsonValueObject>(E));
				}
				J->SetArrayField(TEXT("cost"), CA);
				Out.Add(MakeShared<FJsonValueObject>(J));
			}
			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetArrayField(TEXT("milestones"), Out);
			Result = FinishJson(Root);
		});
		return {Result.Contains(TEXT("\"error\"")), Result};
	}

	FMcpToolResult ToolPortableMiner(const TSharedPtr<FJsonObject>& Args)
	{
		FString Mode = TEXT("list"), Resource;
		Args->TryGetStringField(TEXT("mode"), Mode);
		Args->TryGetStringField(TEXT("resource"), Resource);
		Mode = Mode.ToLower();
		double NX = 0, NY = 0;
		const bool bSpot = Args->TryGetNumberField(TEXT("near_x"), NX) && Args->TryGetNumberField(TEXT("near_y"), NY);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&]()
		{
			TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
			AFGCharacterPlayer* Char = PlayerChar(World);
			UFGInventoryComponent* Inv = Char ? Char->GetInventory() : nullptr;
			if (!Inv) { Result = TEXT("{\"error\":\"no player inventory\"}"); return; }
			const FVector P = Char->GetActorLocation();
			TArray<AFGPortableMiner*> Near;
			TSet<AFGResourceNode*> Taken;
			for (TActorIterator<AFGPortableMiner> It(World); It; ++It)
			{
				if (It->mExtractResourceNode) Taken.Add(It->mExtractResourceNode);
				if (FVector::Dist2D(It->GetActorLocation(), P) <= kCollectCm) Near.Add(*It);
			}

			if (Mode == TEXT("place"))
			{
				TArray<FString> NearNames;
				TSubclassOf<UFGItemDescriptor> PM = FindItemDescriptor(TEXT("Portable Miner"), NearNames);
				if (!PM || Inv->GetNumItems(PM) < 1) { Result = TEXT("{\"error\":\"no Portable Miner in the player's inventory\",\"missing\":[{\"item\":\"Portable Miner\",\"need\":1,\"have\":0}]}"); return; }
				TSubclassOf<AFGEquipment> Eq = UFGEquipmentDescriptor::GetEquipmentClass(PM);
				UObject* EqCDO = Eq ? Eq->GetDefaultObject() : nullptr;
				FClassProperty* CP = CastField<FClassProperty>(FindProp(EqCDO, TEXT("mPortableMinerClass")));
				UClass* MinerCls = CP ? Cast<UClass>(CP->GetObjectPropertyValue_InContainer(EqCDO)) : nullptr;
				if (!MinerCls) { Result = TEXT("{\"error\":\"portable miner class not found\"}"); return; }
				// Nearest free solid node near the player that has no portable miner yet.
				const FVector Spot(NX * 100.0, NY * 100.0, 0);
				AFGResourceNode* Node = nullptr;
				double BestD = 1e18;
				for (TActorIterator<AFGResourceNode> It(World); It; ++It)
				{
					AFGResourceNode* N = *It;
					if (!IsValid(N) || N->IsOccupied() || Taken.Contains(N)) continue;
					if (FVector::Dist2D(N->GetActorLocation(), P) > kCollectCm) continue;
					TSubclassOf<UFGResourceDescriptor> R = N->GetResourceClass();
					if (!R || UFGItemDescriptor::GetForm(R) != EResourceForm::RF_SOLID) continue;
					if (!Resource.IsEmpty() && !ItemName(R).Contains(Resource, ESearchCase::IgnoreCase)) continue;
					const double D = FVector::DistSquared2D(N->GetActorLocation(), bSpot ? Spot : P);
					if (D < BestD) { BestD = D; Node = N; }
				}
				if (!Node)
				{
					Result = FString::Printf(TEXT("{\"error\":\"no free %s node within 300 m of the player without a portable miner\"}"),
						Resource.IsEmpty() ? TEXT("solid") : *Resource);
					return;
				}
				FActorSpawnParameters SP;
				SP.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
				SP.bDeferConstruction = true;
				AFGPortableMiner* M = World->SpawnActor<AFGPortableMiner>(MinerCls, Node->GetActorLocation(), FRotator::ZeroRotator, SP);
				if (!M) { Result = TEXT("{\"error\":\"could not place the portable miner\"}"); return; }
				M->mExtractResourceNode = Node;
				if (AFGPlayerState* PS = Char->GetPlayerState<AFGPlayerState>()) M->SetOwningPlayerState(PS);
				M->FinishSpawning(FTransform(FRotator::ZeroRotator, Node->GetActorLocation()));
				Inv->Remove(PM, 1);
				J->SetStringField(TEXT("placed"), ResName(Node));
				J->SetNumberField(TEXT("x"), FMath::RoundToInt(Node->GetActorLocation().X / 100.0));
				J->SetNumberField(TEXT("y"), FMath::RoundToInt(Node->GetActorLocation().Y / 100.0));
				Near.Add(M);
			}
			else if (Mode == TEXT("collect"))
			{
				TMap<FString, int32> Got;
				bool bFull = false;
				for (AFGPortableMiner* M : Near)
				{
					UFGInventoryComponent* O = M->GetOutputInventory();
					if (!O) continue;
					for (int32 i = 0; i < O->GetSizeLinear(); ++i)
					{
						FInventoryStack S;
						if (!O->GetStackFromIndex(i, S) || !S.HasItems()) continue;
						const int32 Added = Inv->AddStack(S, true);
						if (Added > 0)
						{
							O->RemoveFromIndex(i, Added);
							Got.FindOrAdd(ItemName(S.Item.GetItemClass())) += Added;
						}
						if (Added < S.NumItems) bFull = true;
					}
				}
				TSharedRef<FJsonObject> G = MakeShared<FJsonObject>();
				for (const TPair<FString, int32>& KV : Got) G->SetNumberField(KV.Key, KV.Value);
				J->SetObjectField(TEXT("collected"), G);
				if (bFull) J->SetStringField(TEXT("note"), TEXT("player inventory full, some left in the miners"));
			}
			else if (Mode == TEXT("pickup"))
			{
				// Pick up the portable miners at a spot (within 6 m of near_x/near_y), like the player does: what they
				// hold and the Portable Miner itself go to the player's inventory. Frees the node for a real Miner.
				if (!bSpot) { Result = TEXT("{\"error\":\"pickup needs near_x and near_y\"}"); return; }
				const FVector Spot(NX * 100.0, NY * 100.0, 0);
				TArray<FString> NearNames;
				TSubclassOf<UFGItemDescriptor> PM = FindItemDescriptor(TEXT("Portable Miner"), NearNames);
				int32 Picked = 0;
				TMap<FString, int32> Got;
				for (int32 k = Near.Num() - 1; k >= 0; --k)
				{
					AFGPortableMiner* M = Near[k];
					if (FVector::Dist2D(M->GetActorLocation(), Spot) > 600.0) continue;
					if (UFGInventoryComponent* O = M->GetOutputInventory())
					{
						TArray<FInventoryStack> St;
						O->GetInventoryStacks(St);
						if (!Inv->HasEnoughSpaceForStacks(St)) { Result = TEXT("{\"error\":\"the player's inventory has no room for what the portable miner holds\"}"); return; }
						for (const FInventoryStack& S : St)
						{
							const int32 A = Inv->AddStack(S, true);
							Got.FindOrAdd(ItemName(S.Item.GetItemClass())) += A;
						}
						O->Empty();
					}
					if (PM) Inv->AddStack(FInventoryStack(1, PM), true);
					M->Destroy();
					Near.RemoveAt(k);
					++Picked;
				}
				TSharedRef<FJsonObject> G = MakeShared<FJsonObject>();
				for (const TPair<FString, int32>& KV : Got) G->SetNumberField(KV.Key, KV.Value);
				J->SetNumberField(TEXT("pickedUp"), Picked);
				J->SetObjectField(TEXT("collected"), G);
			}
			else if (Mode != TEXT("list"))
			{
				Result = TEXT("{\"error\":\"mode must be place, collect, pickup or list\"}");
				return;
			}
			TArray<TSharedPtr<FJsonValue>> L;
			for (AFGPortableMiner* M : Near)
			{
				TSharedRef<FJsonObject> E = MakeShared<FJsonObject>();
				E->SetStringField(TEXT("resource"), ResName(M->mExtractResourceNode));
				E->SetNumberField(TEXT("x"), FMath::RoundToInt(M->GetActorLocation().X / 100.0));
				E->SetNumberField(TEXT("y"), FMath::RoundToInt(M->GetActorLocation().Y / 100.0));
				int32 Held = 0;
				if (UFGInventoryComponent* O = M->GetOutputInventory())
				{
					TArray<FInventoryStack> St;
					O->GetInventoryStacks(St);
					for (const FInventoryStack& S : St) Held += S.NumItems;
				}
				E->SetNumberField(TEXT("holds"), Held);
				E->SetBoolField(TEXT("producing"), M->IsProducing());
				L.Add(MakeShared<FJsonValueObject>(E));
			}
			J->SetArrayField(TEXT("portableMiners"), L);
			Result = FinishJson(J);
		});
		return {Result.Contains(TEXT("\"error\"")), Result};
	}

	FMcpToolResult ToolLoadGame(const TSharedPtr<FJsonObject>& Args)
	{
		// Opens a save by name (from the main menu or in game), as the game's Load does. The world
		// reloads right after this answers; poll get_game_info until mapName is no longer the menu.
		FString Name;
		Args->TryGetStringField(TEXT("name"), Name);
		FString Clean;
		for (TCHAR C : Name.Left(64))
			if (FChar::IsAlnum(C) || C == TEXT(' ') || C == TEXT('_') || C == TEXT('-')) Clean.AppendChar(C);
		Clean.TrimStartAndEndInline();
		if (Clean.IsEmpty())
			return {true, TEXT("{\"error\":\"name required (the save file name without .sav)\"}")};
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no world\"}")};
		RunOnGameThread([&World, &Clean]()
		{
			UGameplayStatics::OpenLevel(World, FName(TEXT("Persistent_Level")), true,
				FString::Printf(TEXT("%s=%s"), AFGGameMode::LoadGameOption, *Clean));
		});
		return {false, FString::Printf(TEXT("{\"loading\":\"%s\"}"), *Clean)};
	}

	FMcpToolResult ToolSaveGame(const TSharedPtr<FJsonObject>& Args)
	{
		// Saves the running game to a named file (as the game's own Save does), so scripts can close the
		// game without losing progress. The save finishes in the background: call again with
		// status=true until pending is false.
		FString Name;
		bool bStatus = false;
		Args->TryGetBoolField(TEXT("status"), bStatus);
		Args->TryGetStringField(TEXT("name"), Name);
		FString Clean;
		for (TCHAR C : Name.Left(64))
			if (FChar::IsAlnum(C) || C == TEXT(' ') || C == TEXT('_') || C == TEXT('-')) Clean.AppendChar(C);
		Clean.TrimStartAndEndInline();
		if (!bStatus && Clean.IsEmpty())
			return {true, TEXT("{\"error\":\"name required (letters, digits, space, _ or -)\"}")};
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, &Clean, bStatus, &Result]()
		{
			UFGSaveSession* Session = UFGSaveSession::Get(World);
			if (!Session) { Result = TEXT("{\"error\":\"no save session\"}"); return; }
			if (bStatus)
			{
				Result = FString::Printf(TEXT("{\"pending\":%s}"), Session->HasSaveGameOperationPending() ? TEXT("true") : TEXT("false"));
				return;
			}
			if (Session->HasSaveGameOperationPending()) { Result = TEXT("{\"error\":\"a save is already running\",\"pending\":true}"); return; }
			Session->SaveGame(Clean, FOnSaveGameComplete(), nullptr);
			Result = FString::Printf(TEXT("{\"saving\":\"%s\",\"pending\":true}"), *Clean);
		});
		return {Result.Contains(TEXT("\"error\"")), Result};
	}

	FMcpToolResult ToolNotifyPlayer(const TSharedPtr<FJsonObject>& Args)
	{
		FString Title = TEXT("Bot"), Message, Sender = TEXT("Bot");
		if (!Args->TryGetStringField(TEXT("message"), Message) || Message.IsEmpty())
			return {true, TEXT("{\"error\":\"message required\"}")};
		Args->TryGetStringField(TEXT("title"), Title);
		Args->TryGetStringField(TEXT("sender"), Sender);
		bool bPopup = true, bChat = true;
		Args->TryGetBoolField(TEXT("popup"), bPopup);
		Args->TryGetBoolField(TEXT("chat"), bChat);
		Message = Message.Left(2000);
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, &Title, &Message, &Sender, bPopup, bChat, &Result]()
		{
			bool bShown = false, bPosted = false;
			APlayerController* PC = World->GetFirstPlayerController();
			if (bPopup && PC)
			{
				UFGBlueprintFunctionLibrary::AddPopupWithCloseDelegate(PC, FText::FromString(Title), FText::FromString(Message),
					FPopupClosed(), PID_OK, nullptr, nullptr, false);
				bShown = true;
			}
			if (bChat)
			{
				if (AFGChatManager* CM = FirstActor<AFGChatManager>(World))
				{
					FChatMessageStruct Msg;
					Msg.MessageText = FText::FromString(Message.Replace(TEXT("\n"), TEXT(" ")));
					Msg.MessageType = EFGChatMessageType::CMT_CustomMessage;
					Msg.MessageSender = FText::FromString(Sender);
					Msg.MessageSenderColor = FLinearColor(1.f, 0.55f, 0.1f);
					CM->BroadcastChatMessage(Msg, nullptr);
					bPosted = true;
				}
			}
			Result = FString::Printf(TEXT("{\"popup\":%s,\"chat\":%s}"), bShown ? TEXT("true") : TEXT("false"), bPosted ? TEXT("true") : TEXT("false"));
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	// Set a class's amount on the To Do list through the game's own server call (it creates the entry).
	bool SetTodoAmountViaServer(UFGShoppingListComponent* SL, UClass* Cls, int32 Amount)
	{
		UFunction* F = SL ? SL->FindFunction(FName(TEXT("Server_SetNumForClassInShoppingList"))) : nullptr;
		if (!F) return false;
		TArray<uint8> Buf;
		Buf.SetNumZeroed(FMath::Max<int32>(F->ParmsSize, 1));
		bool bClass = false, bNum = false;
		for (TFieldIterator<FProperty> It(F); It && It->HasAnyPropertyFlags(CPF_Parm); ++It)
		{
			if (FObjectPropertyBase* OP = CastField<FObjectPropertyBase>(*It)) { OP->SetObjectPropertyValue_InContainer(Buf.GetData(), Cls); bClass = true; }
			else if (FIntProperty* IP = CastField<FIntProperty>(*It)) { IP->SetPropertyValue_InContainer(Buf.GetData(), Amount); bNum = true; }
		}
		if (!bClass || !bNum) return false;
		SL->ProcessEvent(F, Buf.GetData());
		return true;
	}

	// Fallback when the server call doesn't create the entry: write the list's own saved entries
	// (mShoppingListClassEntries: ObjectClass + Amount) and let it rebuild its objects as on a client.
	bool SetTodoAmountDirect(UFGShoppingListComponent* SL, UClass* Cls, int32 Amount)
	{
		FArrayProperty* AP = SL ? FindFProperty<FArrayProperty>(SL->GetClass(), TEXT("mShoppingListClassEntries")) : nullptr;
		FStructProperty* SP = AP ? CastField<FStructProperty>(AP->Inner) : nullptr;
		if (!SP) return false;
		FObjectPropertyBase* ClsP = FindFProperty<FObjectPropertyBase>(SP->Struct, TEXT("ObjectClass"));
		FIntProperty* AmtP = FindFProperty<FIntProperty>(SP->Struct, TEXT("Amount"));
		if (!ClsP || !AmtP) return false;
		FScriptArrayHelper H(AP, AP->ContainerPtrToValuePtr<void>(SL));
		int32 Idx = INDEX_NONE;
		for (int32 i = 0; i < H.Num(); ++i)
			if (ClsP->GetObjectPropertyValue_InContainer(H.GetRawPtr(i)) == Cls) { Idx = i; break; }
		if (Idx == INDEX_NONE)
		{
			if (Amount <= 0) return true;
			Idx = H.AddValue();
			ClsP->SetObjectPropertyValue_InContainer(H.GetRawPtr(Idx), Cls);
		}
		if (Amount <= 0) H.RemoveValues(Idx, 1);
		else AmtP->SetPropertyValue_InContainer(H.GetRawPtr(Idx), Amount);
		if (UFunction* F = SL->FindFunction(FName(TEXT("OnRep_ShoppingListClassEntries"))))
			SL->ProcessEvent(F, nullptr);
		return true;
	}

	// The game's To Do list (the shopping list): add, top up to, or take off buildings by recipe, or list it.
	// The game itself then shows the total materials and what the player already has.
	FMcpToolResult ToolTodo(const TSharedPtr<FJsonObject>& Args)
	{
		FString Mode = TEXT("add");
		Args->TryGetStringField(TEXT("mode"), Mode);
		Mode = Mode.ToLower();
		if (Mode != TEXT("add") && Mode != TEXT("ensure") && Mode != TEXT("remove") && Mode != TEXT("list"))
			return {true, TEXT("{\"error\":\"mode must be add, ensure, remove or list\"}")};
		TArray<TPair<FString, int32>> Want;
		const TArray<TSharedPtr<FJsonValue>>* Items = nullptr;
		if (Args->TryGetArrayField(TEXT("items"), Items) && Items)
		{
			for (const TSharedPtr<FJsonValue>& V : *Items)
			{
				const TSharedPtr<FJsonObject>* O = nullptr;
				if (!V.IsValid() || !V->TryGetObject(O) || !O) continue;
				FString Q; double N = 1;
				(*O)->TryGetStringField(TEXT("query"), Q);
				(*O)->TryGetNumberField(TEXT("amount"), N);
				if (!Q.IsEmpty()) Want.Add({Q, FMath::Clamp(FMath::RoundToInt(N), 0, 9999)});
			}
		}
		if (Mode != TEXT("list") && Want.Num() == 0)
			return {true, TEXT("{\"error\":\"items [{query, amount}] required\"}")};
		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, &Mode, &Want, &Result]()
		{
			APlayerController* PC = World->GetFirstPlayerController();
			UFGShoppingListComponent* SL = PC ? UFGShoppingListComponent::GetShoppingListComponent(PC) : nullptr;
			if (!SL) { Result = TEXT("{\"error\":\"To Do list not found\"}"); return; }
			TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
			TArray<TSharedPtr<FJsonValue>> Done;
			for (const TPair<FString, int32>& W : Want)
			{
				TSharedRef<FJsonObject> E = MakeShared<FJsonObject>();
				E->SetStringField(TEXT("query"), W.Key);
				// An exact part name first (Cable: the building search would match a locked "...Cable..." building),
				// then a building. The list counts recipe runs, so a part's item count becomes runs.
				int32 Runs = W.Value;
				TSubclassOf<UFGRecipe> R = ItemRecipeFor(World, W.Key);
				const bool bPart = R && !UFGRecipe::GetProducedIn(R).ContainsByPredicate(
					[](TSubclassOf<UObject> C) { return C && C->GetName().Contains(TEXT("BuildGun")); });
				if (bPart)
				{
					const TArray<FItemAmount> Prods = UFGRecipe::GetProducts(R);
					if (!Prods.IsEmpty() && Prods[0].Amount > 1) Runs = FMath::DivideAndRoundUp(Runs, Prods[0].Amount);
					E->SetBoolField(TEXT("part"), true);
				}
				else R = RecipeFor(*W.Key);
				if (!R) { E->SetStringField(TEXT("error"), TEXT("no building or part recipe matched")); Done.Add(MakeShared<FJsonValueObject>(E)); continue; }
				if (Mode != TEXT("remove") && !IsRecipeUnlocked(World, R))
				{
					// The game's list only takes what this save can build.
					E->SetStringField(TEXT("error"), TEXT("locked"));
					Done.Add(MakeShared<FJsonValueObject>(E));
					continue;
				}
				bool bFound = false;
				UFGShoppingListObject* Obj = SL->GetShoppingListObjectFromClass(R.Get(), bFound);
				const int32 Cur = (Obj && bFound) ? Obj->GetAmount() : 0;
				int32 New = Cur;
				if (Mode == TEXT("add")) New = Cur + Runs;
				else if (Mode == TEXT("ensure")) New = FMath::Max(Cur, Runs);
				else if (Mode == TEXT("remove")) New = FMath::Max(0, Cur - Runs);
				if (New != Cur)
				{
					if (Obj && bFound) Obj->SetAmount(New);
					else
					{
						SetTodoAmountViaServer(SL, R.Get(), New);
						bool bNow = false;
						UFGShoppingListObject* Now = SL->GetShoppingListObjectFromClass(R.Get(), bNow);
						if (!(Now && bNow && Now->GetAmount() == New))
						{
							if (SetTodoAmountDirect(SL, R.Get(), New)) E->SetStringField(TEXT("via"), TEXT("entries"));
							else E->SetStringField(TEXT("error"), TEXT("could not add to the To Do list"));
						}
					}
				}
				bool bAfter = false;
				UFGShoppingListObject* After = SL->GetShoppingListObjectFromClass(R.Get(), bAfter);
				{
					const UFGRecipe* RC = R->GetDefaultObject<UFGRecipe>();
					E->SetStringField(TEXT("item"), (RC && !RC->GetProducts().IsEmpty()) ? ItemName(RC->GetProducts()[0].ItemClass) : W.Key);
				}
				E->SetNumberField(TEXT("was"), Cur);
				E->SetNumberField(TEXT("now"), (After && bAfter) ? After->GetAmount() : 0);
				Done.Add(MakeShared<FJsonValueObject>(E));
			}
			if (Done.Num() > 0) J->SetArrayField(TEXT("changed"), Done);
			TArray<UFGShoppingListObject*> All;
			SL->GetShoppingListObjects(All);
			TArray<TSharedPtr<FJsonValue>> List;
			for (UFGShoppingListObject* O : All)
			{
				if (!O || O->GetAmount() <= 0) continue;
				TSharedRef<FJsonObject> L = MakeShared<FJsonObject>();
				L->SetStringField(TEXT("name"), O->GetShoppingListNameAsString());
				L->SetNumberField(TEXT("amount"), O->GetAmount());
				List.Add(MakeShared<FJsonValueObject>(L));
			}
			J->SetArrayField(TEXT("list"), List);
			TArray<TSharedPtr<FJsonValue>> Cost;
			for (const FItemAmount& A : SL->GetShoppingListCost())
			{
				TSharedRef<FJsonObject> C = MakeShared<FJsonObject>();
				C->SetStringField(TEXT("item"), ItemName(A.ItemClass));
				C->SetNumberField(TEXT("count"), A.Amount);
				Cost.Add(MakeShared<FJsonValueObject>(C));
			}
			J->SetArrayField(TEXT("totalCost"), Cost);
			if (FArrayProperty* AP = FindFProperty<FArrayProperty>(SL->GetClass(), TEXT("mShoppingListClassEntries")))
			{
				FScriptArrayHelper H(AP, AP->ContainerPtrToValuePtr<void>(SL));
				J->SetNumberField(TEXT("savedEntries"), H.Num());  // what the save holds, for checking
			}
			Result = FinishJson(J);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolConstructTest(const TSharedPtr<FJsonObject>& Args)
	{
		FString Query;
		if (!Args->TryGetStringField(TEXT("query"), Query) || Query.IsEmpty())
			return {true, TEXT("{\"error\":\"query required\"}")};
		double X = 0, Y = 0, Z = 0;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y) || !Args->TryGetNumberField(TEXT("z"), Z))
			return {true, TEXT("{\"error\":\"x,y,z required\"}")};

		UWorld* World = GetGameWorld();
		if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
		FString Result;
		RunOnGameThread([&World, &Query, X, Y, Z, &Result]()
		{
			TSubclassOf<UFGRecipe> Recipe = nullptr;
			FString ProductName;
			TArray<FString> Near;
			if (!ResolveBuildRecipe(Query, Recipe, ProductName, Near))
			{
				Result = TEXT("{\"error\":\"no recipe\"}");
				return;
			}
			APlayerController* PC = World->GetFirstPlayerController();
			AFGCharacterPlayer* Char = PC ? Cast<AFGCharacterPlayer>(PC->GetPawn()) : nullptr;
			const FVector Target(X * 100.0, Y * 100.0, Z * 100.0);
			AFGHologram* H = AFGHologram::SpawnHologramFromRecipe(Recipe, Char ? (AActor*)Char : (AActor*)World->GetWorldSettings(), Target, Char);
			if (!H) { Result = TEXT("{\"error\":\"holo spawn failed\"}"); return; }

			FHitResult PlaceHit;
			FCollisionQueryParams Params(FName(TEXT("McpCtTrace")));
			bool bReal = World->LineTraceSingleByChannel(PlaceHit, Target + FVector(0, 0, 3000.0), Target - FVector(0, 0, 5000.0), ECC_Visibility, Params);
			H->UpdateHologramPlacement(bReal ? PlaceHit : MakePointHit(Target, nullptr, FVector::UpVector));

			const bool bCanBefore = H->CanConstruct();
			TArray<TSubclassOf<UFGConstructDisqualifier>> Dq;
			H->GetConstructDisqualifiers(Dq);
			FString DqList;
			for (auto& D : Dq) { if (!D) continue; const UFGConstructDisqualifier* C = D->GetDefaultObject<UFGConstructDisqualifier>(); DqList += D->GetName() + (C && CastField<FBoolProperty>(C->GetClass()->FindPropertyByName(FName(TEXT("mIsSoftDisqualifier")))) ? TEXT("") : TEXT("")); DqList += TEXT(";"); }

			H->ResetConstructDisqualifiers();
			H->SetPlacementMaterialState(EHologramMaterialState::HMS_OK);
			const bool bCanAfter = H->CanConstruct();

			AActor* Built = nullptr;
			FString Err;
			TArray<AActor*> Children;
			// Wrap: Construct may assert/crash if truly invalid; we accept the risk deliberately (throwaway test).
			if (AFGBuildableHologram* BH = Cast<AFGBuildableHologram>(H))
				Built = BH->Construct(Children, FNetConstructionID());
			else
				Built = H->Construct(Children, FNetConstructionID());
			H->Destroy();
			if (Built)
			{
				const FVector L = Built->GetActorLocation();
				Result = FString::Printf(TEXT("{\"constructed\":\"%s\",\"at\":{\"x\":%.1f,\"y\":%.1f,\"z\":%.1f},\"canBefore\":%s,\"canAfterReset\":%s,\"dqWas\":\"%s\"}"),
					*Built->GetClass()->GetName(), L.X / 100.0, L.Y / 100.0, L.Z / 100.0,
					bCanBefore ? TEXT("true") : TEXT("false"), bCanAfter ? TEXT("true") : TEXT("false"), *DqList);
			}
			else
			{
				Result = FString::Printf(TEXT("{\"constructed\":null,\"canBefore\":%s,\"canAfterReset\":%s,\"dqWas\":\"%s\"}"),
					bCanBefore ? TEXT("true") : TEXT("false"), bCanAfter ? TEXT("true") : TEXT("false"), *DqList);
			}
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	// Convert lightweight (instanced) buildables - foundations especially - into
	// real registered actors within a radius, using the game's own converter
	// subsystem (same mechanism that triggers when a player walks up to them).
	FMcpToolResult ToolLightweightConvert(const TSharedPtr<FJsonObject>& Args)
	{
		double X = 0, Y = 0, Z = 0, R = 15;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y) || !Args->TryGetNumberField(TEXT("z"), Z))
		{
			return {true, TEXT("{\"error\":\"arguments x,y,z (meters) required\"}")};
		}
		Args->TryGetNumberField(TEXT("radius_m"), R);

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}

		FString Result;
		RunOnGameThread([&World, X, Y, Z, R, &Result]()
		{
			AFGLightweightBuildableSubsystem* LW = AFGLightweightBuildableSubsystem::Get(World);
			if (!LW)
			{
				Result = TEXT("{\"error\":\"no lightweight subsystem\"}");
				return;
			}
			const FVector Target(X * 100.0, Y * 100.0, Z * 100.0);
			AActor* A = LW->AddInstanceConverterInstigator((float)(R * 100.0), nullptr, FTransform(Target));
			Result = A ? TEXT("{\"converter\":true}") : TEXT("{\"error\":\"converter not added\"}");
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	// List lightweight (instanced) buildables - foundations/walls/etc stored without actors.
	FMcpToolResult ToolLightweightList(const TSharedPtr<FJsonObject>& Args)
	{
		double X = 0, Y = 0, Z = 0, R = 50;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y))
		{
			return {true, TEXT("{\"error\":\"arguments x,y required\"}")};
		}
		Args->TryGetNumberField(TEXT("z"), Z);
		Args->TryGetNumberField(TEXT("radius_m"), R);
		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, X, Y, Z, R, &Result]()
		{
			AFGLightweightBuildableSubsystem* LW = AFGLightweightBuildableSubsystem::Get(World);
			if (!LW)
			{
				Result = TEXT("{\"error\":\"no lightweight subsystem\"}");
				return;
			}
			const FVector Target(X * 100.0, Y * 100.0, Z * 100.0);
			const double R2 = R * 100.0 * (R * 100.0);
			FString Items;
			int32 Total = 0;
			for (const auto& Kv : LW->GetAllLightweightBuildableInstances())
			{
				const FString Cls = Kv.Key ? Kv.Key->GetName() : TEXT("?");
				for (int32 i = 0; i < Kv.Value.Num(); ++i)
				{
					const FRuntimeBuildableInstanceData& D = Kv.Value[i];
					if (!D.BuiltWithRecipe) continue;
					const FVector L = D.Transform.GetTranslation();
					if (FVector::DistSquared(L, Target) > R2) continue;
					++Total;
					const FRotator Rot = D.Transform.Rotator();
					if (Items.Len() > 0) Items += TEXT(",");
					Items += FString::Printf(TEXT("{\"cls\":\"%s\",\"idx\":%d,\"x\":%.1f,\"y\":%.1f,\"z\":%.1f,\"yaw\":%.0f}"),
						*Cls, i, L.X / 100.0, L.Y / 100.0, L.Z / 100.0, Rot.Yaw);
				}
			}
			Result = FString::Printf(TEXT("{\"total\":%d,\"items\":[%s]}"), Total, *Items);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	// Remove lightweight instances within radius (cleanup of misplaced lightweights).
	FMcpToolResult ToolLightweightRemove(const TSharedPtr<FJsonObject>& Args)
	{
		double X = 0, Y = 0, Z = 0, R = 50;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y))
		{
			return {true, TEXT("{\"error\":\"arguments x,y required\"}")};
		}
		Args->TryGetNumberField(TEXT("z"), Z);
		Args->TryGetNumberField(TEXT("radius_m"), R);
		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		FString Result;
		RunOnGameThread([&World, X, Y, Z, R, &Result]()
		{
			AFGLightweightBuildableSubsystem* LW = AFGLightweightBuildableSubsystem::Get(World);
			if (!LW)
			{
				Result = TEXT("{\"error\":\"no lightweight subsystem\"}");
				return;
			}
			const FVector Target(X * 100.0, Y * 100.0, Z * 100.0);
			const double R2 = R * 100.0 * (R * 100.0);
			int32 Removed = 0;
			TArray<TSubclassOf<AFGBuildable>> Keys;
			for (const auto& Kv : LW->GetAllLightweightBuildableInstances()) Keys.Add(Kv.Key);
			for (TSubclassOf<AFGBuildable> Cls : Keys)
			{
				const TArray<FRuntimeBuildableInstanceData>* Arr = nullptr;
				for (const auto& Kv : LW->GetAllLightweightBuildableInstances())
					if (Kv.Key == Cls) { Arr = &Kv.Value; break; }
				if (!Arr) continue;
				TArray<int32> Hits;
				for (int32 i = 0; i < Arr->Num(); ++i)
				{
					const FRuntimeBuildableInstanceData& D = (*Arr)[i];
					if (!D.BuiltWithRecipe) continue;
					if (FVector::DistSquared(D.Transform.GetTranslation(), Target) <= R2) Hits.Add(i);
				}
				for (int32 i = Hits.Num() - 1; i >= 0; --i)
				{
					LW->InvalidateRuntimeInstanceDataForIndex(Cls, Hits[i]);
					LW->RemoveByInstanceIndex(Cls, Hits[i]);
					++Removed;
				}
			}
			Result = FString::Printf(TEXT("{\"removed\":%d}"), Removed);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolTeleportPlayer(const TSharedPtr<FJsonObject>& Args)
	{
		double X = 0, Y = 0, Z = 0;
		if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y) || !Args->TryGetNumberField(TEXT("z"), Z))
		{
			return {true, TEXT("{\"error\":\"arguments x,y,z (meters) required\"}")};
		}

		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}

		FString Result;
		RunOnGameThread([&World, X, Y, Z, &Result]()
		{
			APlayerController* PC = World->GetFirstPlayerController();
			APawn* Pawn = PC ? PC->GetPawn() : nullptr;
			if (!Pawn)
			{
				Result = TEXT("{\"error\":\"no player pawn\"}");
				return;
			}
			const FVector Target(X * 100.0, Y * 100.0, Z * 100.0);
			FHitResult Hit;
			const bool bOk = Pawn->K2_SetActorLocation(Target, false, Hit, true);
			Result = bOk ? TEXT("{\"ok\":true}") : TEXT("{\"error\":\"move blocked\"}");
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}
}

FMcpToolResult ToolSpawnBuildable(const TSharedPtr<FJsonObject>& Args)
{
	FString Query;
	if (!Args->TryGetStringField(TEXT("query"), Query) || Query.IsEmpty())
		return {true, TEXT("{\"error\":\"query (class name substring, e.g. Build_Hub_C) required\"}")};
	double X = 0, Y = 0, Z = 0, Yaw = 0;
	Args->TryGetNumberField(TEXT("x"), X);
	Args->TryGetNumberField(TEXT("y"), Y);
	Args->TryGetNumberField(TEXT("z"), Z);
	Args->TryGetNumberField(TEXT("yaw"), Yaw);

	UWorld* World = GetGameWorld();
	if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
	FString Result;
	RunOnGameThread([&World, Query, X, Y, Z, Yaw, &Result]()
	{
		TArray<FString> Near;
		UClass* Cls = FindClassByPattern(AFGBuildable::StaticClass(), Query, Near);
		if (!Cls)
		{
			FString NearJ;
			for (int32 i = 0; i < Near.Num(); ++i)
			{
				if (i) NearJ += TEXT(",");
				NearJ += FString::Printf(TEXT("\"%s\""), *Near[i]);
			}
			Result = FString::Printf(TEXT("{\"error\":\"buildable class not found for '%s'\",\"near\":[%s]}"), *Query, *NearJ);
			return;
		}
		FTransform T(FRotator(0.0, Yaw, 0.0), FVector(X * 100.0, Y * 100.0, Z * 100.0));
		AFGBuildableSubsystem* BS = AFGBuildableSubsystem::Get(World);
		AFGBuildable* B = nullptr;
		if (BS)
		{
			B = BS->BeginSpawnBuildable(Cls, T);
			if (B) UGameplayStatics::FinishSpawningActor(B, T);
		}
		if (!B)
		{
			B = World->SpawnActorDeferred<AFGBuildable>(Cls, T, nullptr, nullptr, ESpawnActorCollisionHandlingMethod::AlwaysSpawn);
			if (B) UGameplayStatics::FinishSpawningActor(B, T);
		}
		const FVector L = B->GetActorLocation();
		Result = FString::Printf(TEXT("{\"spawned\":\"%s\",\"at\":{\"x\":%.1f,\"y\":%.1f,\"z\":%.1f},\"root\":%s}"),
			*B->GetClass()->GetName(), L.X / 100.0, L.Y / 100.0, L.Z / 100.0,
			B->GetRootComponent() ? TEXT("true") : TEXT("false"));
	});
	return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
}

FMcpToolResult ToolMoveBuildable(const TSharedPtr<FJsonObject>& Args)
{
	FString NameFilter;
	if (!Args->TryGetStringField(TEXT("name"), NameFilter) || NameFilter.IsEmpty())
		return {true, TEXT("{\"error\":\"name filter required\"}")};
	double NX = 0, NY = 0, NZ = 0, X = 0, Y = 0, Z = 0;
	Args->TryGetNumberField(TEXT("near_x"), NX);
	Args->TryGetNumberField(TEXT("near_y"), NY);
	Args->TryGetNumberField(TEXT("near_z"), NZ);
	double Radius = 500.0;
	Args->TryGetNumberField(TEXT("radius_m"), Radius);
	bool bDestroy = false;
	Args->TryGetBoolField(TEXT("destroy"), bDestroy);
	if (!Args->TryGetNumberField(TEXT("x"), X) || !Args->TryGetNumberField(TEXT("y"), Y) || !Args->TryGetNumberField(TEXT("z"), Z))
		return {true, TEXT("{\"error\":\"target x,y,z required\"}")};
	UWorld* World = GetGameWorld();
	if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
	FString Result;
	RunOnGameThread([&World, NameFilter, NX, NY, NZ, Radius, X, Y, Z, bDestroy, &Result]()
	{
		const FVector Center(NX * 100.0, NY * 100.0, NZ * 100.0);
		const FString F = LowerUnicode(NameFilter);
		AFGBuildable* Best = nullptr;
		float BestD = TNumericLimits<float>::Max();
		for (TActorIterator<AFGBuildable> It(World); It; ++It)
		{
			if (!*It || !IsValid(*It) || (*It)->IsValidLowLevelFast(true) == false) continue;
			AFGBuildable* B = *It;
			if (!B || !IsValid(B) || B->IsValidLowLevelFast(true) == false) continue;
			if (!LowerUnicode(B->GetClass()->GetName()).Contains(F)) continue;
			const float D = FVector::Dist(B->GetActorLocation(), Center);
			if (D < BestD && D < Radius * 100.0) { BestD = D; Best = B; }
		}
		if (!Best)
		{
			Result = TEXT("{\"error\":\"no matching buildable near\"}");
			return;
		}
		const FVector To(X * 100.0, Y * 100.0, Z * 100.0);
		FHitResult IgnoreHit;
		const bool bMoved = Best->K2_SetActorLocationAndRotation(To, Best->GetActorRotation(), false, IgnoreHit, true);
		if (bDestroy)
		{
			Best->K2_DestroyActor();
			Result = TEXT("{\"destroyed\":true}");
			return;
		}
		const FVector L = Best->GetActorLocation();
		Result = FString::Printf(TEXT("{\"moved\":%s,\"class\":\"%s\",\"from_d_m\":%.1f,\"at\":{\"x\":%.2f,\"y\":%.2f,\"z\":%.2f}}"),
			bMoved ? TEXT("true") : TEXT("false"), *Best->GetClass()->GetName(), BestD / 100.0, L.X / 100.0, L.Y / 100.0, L.Z / 100.0);
	});
	return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
}

FMcpToolResult ToolSetPhase(const TSharedPtr<FJsonObject>& Args)
{
	double Index = 0;
	if (!Args->TryGetNumberField(TEXT("index"), Index))
		return {true, TEXT("{\"error\":\"index (game phase number) required\"}")};

	UWorld* World = GetGameWorld();
	if (!World) return {true, TEXT("{\"error\":\"no active game world\"}")};
	FString Result;
	RunOnGameThread([&World, Index, &Result]()
	{
		AFGGamePhaseManager* PM = AFGGamePhaseManager::Get(World);
		if (!PM)
		{
			Result = TEXT("{\"error\":\"phase manager unavailable\"}");
			return;
		}
		const bool bOk = PM->SetGamePhaseFromGamePhaseIndex((int32)Index);
		const int32 After = PM->GetGamePhaseIndexFromGamePhase(PM->GetCurrentGamePhase());
		Result = FString::Printf(TEXT("{\"ok\":%s,\"wanted\":%d,\"after\":%d}"),
			bOk ? TEXT("true") : TEXT("false"), (int32)Index, After);
	});
	return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
}


	FMcpToolResult ToolListTrains(const TSharedPtr<FJsonObject>& Args)
	{
		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}
		int32 Limit = 50;
		Args->TryGetNumberField(TEXT("limit"), Limit);

		FString Result;
		RunOnGameThread([&World, Limit, &Result]()
		{
			AFGRailroadSubsystem* RS = AFGRailroadSubsystem::Get(World);
			if (!RS)
			{
				Result = TEXT("{\"error\":\"no railroad subsystem found\"}");
				return;
			}

			TArray<AFGTrain*> AllTrains;
			RS->GetAllTrains(AllTrains);

			TArray<TSharedPtr<FJsonValue>> TrainItems;
			for (AFGTrain* Train : AllTrains)
			{
				if (!Train || !IsValid(Train)) continue;
				if (TrainItems.Num() >= Limit) break;

				TSharedRef<FJsonObject> TrainObj = MakeShared<FJsonObject>();
				TrainObj->SetStringField(TEXT("name"), Train->GetTrainName().ToString());
				TrainObj->SetBoolField(TEXT("isSelfDriving"), Train->IsSelfDrivingEnabled());

				// Locomotives / Vehicles
				TArray<TSharedPtr<FJsonValue>> VehiclesArr;
				if (AFGLocomotive* Master = Train->GetMultipleUnitMaster())
				{
					if (IsValid(Master))
					{
						const FVector Loc = Master->GetActorLocation();
						TSharedRef<FJsonObject> VObj = MakeShared<FJsonObject>();
						VObj->SetStringField(TEXT("class"), Master->GetClass()->GetName());
						VObj->SetNumberField(TEXT("x"), Loc.X / 100.0);
						VObj->SetNumberField(TEXT("y"), Loc.Y / 100.0);
						VObj->SetNumberField(TEXT("z"), Loc.Z / 100.0);
						VehiclesArr.Add(MakeShared<FJsonValueObject>(VObj));
					}
				}
				TrainObj->SetArrayField(TEXT("vehicles"), VehiclesArr);

				// Timetable
				AFGRailroadTimeTable* TT = Train->GetTimeTable();
				if (TT)
				{
					TrainObj->SetNumberField(TEXT("currentStop"), TT->GetCurrentStop());
					TArray<FTimeTableStop> Stops;
					TT->GetStops(Stops);
					TArray<TSharedPtr<FJsonValue>> StopsArr;
					for (int32 i = 0; i < Stops.Num(); ++i)
					{
						const FTimeTableStop& Stop = Stops[i];
						TSharedRef<FJsonObject> StopObj = MakeShared<FJsonObject>();
						StopObj->SetNumberField(TEXT("index"), i);
						FString StationName = TEXT("Unknown");
						if (Stop.Station && IsValid(Stop.Station))
						{
							StationName = Stop.Station->GetStationName().ToString();
							const FVector SLoc = Stop.Station->GetActorLocation();
							StopObj->SetNumberField(TEXT("x"), SLoc.X / 100.0);
							StopObj->SetNumberField(TEXT("y"), SLoc.Y / 100.0);
							StopObj->SetNumberField(TEXT("z"), SLoc.Z / 100.0);
						}
						StopObj->SetStringField(TEXT("stationName"), StationName);
						StopObj->SetNumberField(TEXT("rule"), (int32)Stop.DockingRuleSet.DockingDefinition);
						StopObj->SetNumberField(TEXT("duration"), Stop.DockingRuleSet.DockForDuration);
						StopsArr.Add(MakeShared<FJsonValueObject>(StopObj));
					}
					TrainObj->SetArrayField(TEXT("stops"), StopsArr);
				}
				else
				{
					TrainObj->SetArrayField(TEXT("stops"), TArray<TSharedPtr<FJsonValue>>());
				}

				TrainItems.Add(MakeShared<FJsonValueObject>(TrainObj));
			}

			TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
			Root->SetNumberField(TEXT("totalTrains"), AllTrains.Num());
			Root->SetArrayField(TEXT("trains"), TrainItems);

			FString Out;
			TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&Out);
			FJsonSerializer::Serialize(Root, Writer);
			Result = MoveTemp(Out);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolSetTrainTimetable(const TSharedPtr<FJsonObject>& Args)
	{
		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}

		FString TrainName;
		Args->TryGetStringField(TEXT("train_name"), TrainName);
		double NX = 0.0, NY = 0.0, NZ = 0.0, Radius = 100.0;
		const bool bNear = Args->TryGetNumberField(TEXT("near_x"), NX)
			&& Args->TryGetNumberField(TEXT("near_y"), NY)
			&& Args->TryGetNumberField(TEXT("near_z"), NZ);
		Args->TryGetNumberField(TEXT("radius_m"), Radius);

		bool bSelfDriving = false;
		const bool bHasSelfDriving = Args->TryGetBoolField(TEXT("self_driving"), bSelfDriving);

		const TArray<TSharedPtr<FJsonValue>>* StopsJson = nullptr;
		Args->TryGetArrayField(TEXT("stops"), StopsJson);

		FString Result;
		RunOnGameThread([&World, TrainName, bNear, NX, NY, NZ, Radius, bHasSelfDriving, bSelfDriving, StopsJson, &Result]()
		{
			AFGRailroadSubsystem* RS = AFGRailroadSubsystem::Get(World);
			if (!RS)
			{
				Result = TEXT("{\"error\":\"no railroad subsystem\"}");
				return;
			}

			TArray<AFGTrain*> AllTrains;
			RS->GetAllTrains(AllTrains);

			// Find target train
			AFGTrain* TargetTrain = nullptr;
			const FVector NearPos(NX * 100.0, NY * 100.0, NZ * 100.0);
			float BestDistSq = (Radius * 100.0) * (Radius * 100.0);

			for (AFGTrain* T : AllTrains)
			{
				if (!T || !IsValid(T)) continue;
				if (!TrainName.IsEmpty() && T->GetTrainName().ToString().Contains(TrainName))
				{
					TargetTrain = T;
					break;
				}
				if (bNear)
				{
					for (const TObjectPtr<AFGRailroadVehicle>& V : T->mConsistData.Vehicles)
					{
						if (!V || !IsValid(V.Get())) continue;
						const float DistSq = FVector::DistSquared(V->GetActorLocation(), NearPos);
						if (DistSq < BestDistSq)
						{
							BestDistSq = DistSq;
							TargetTrain = T;
						}
					}
					if (AFGLocomotive* Master = T->GetMultipleUnitMaster())
					{
						const float DistSq = FVector::DistSquared(Master->GetActorLocation(), NearPos);
						if (DistSq < BestDistSq)
						{
							BestDistSq = DistSq;
							TargetTrain = T;
						}
					}
				}
			}

			if (!TargetTrain)
			{
				Result = TEXT("{\"error\":\"no matching train found\"}");
				return;
			}

			AFGRailroadTimeTable* TT = TargetTrain->GetTimeTable();
			if (!TT)
			{
				TT = TargetTrain->NewTimeTable();
			}
			if (!TT)
			{
				Result = TEXT("{\"error\":\"failed to get or create timetable for train\"}");
				return;
			}

			// Collect all stations in world to resolve station names / coordinates
			TArray<AFGTrainStationIdentifier*> AllStations;
			RS->GetAllTrainStations(AllStations);

			if (StopsJson)
			{
				TArray<FTimeTableStop> NewStops;
				for (const TSharedPtr<FJsonValue>& StopVal : *StopsJson)
				{
					const TSharedPtr<FJsonObject> StopObj = StopVal->AsObject();
					if (!StopObj.IsValid()) continue;

					FString StationName;
					StopObj->TryGetStringField(TEXT("station_name"), StationName);
					double SX = 0.0, SY = 0.0, SZ = 0.0;
					const bool bStopNear = StopObj->TryGetNumberField(TEXT("near_x"), SX)
						&& StopObj->TryGetNumberField(TEXT("near_y"), SY)
						&& StopObj->TryGetNumberField(TEXT("near_z"), SZ);

					AFGTrainStationIdentifier* BestStation = nullptr;
					float BestStationDistSq = 1e12f;

					for (AFGTrainStationIdentifier* St : AllStations)
					{
						if (!St || !IsValid(St)) continue;
						if (!StationName.IsEmpty() && St->GetStationName().ToString().Contains(StationName))
						{
							BestStation = St;
							break;
						}
						if (bStopNear)
						{
							const float DSq = FVector::DistSquared(St->GetActorLocation(), FVector(SX * 100.0, SY * 100.0, SZ * 100.0));
							if (DSq < BestStationDistSq)
							{
								BestStationDistSq = DSq;
								BestStation = St;
							}
						}
					}

					if (!BestStation)
					{
						Result = FString::Printf(TEXT("{\"error\":\"station not found: %s\"}"), *StationName);
						return;
					}

					FTimeTableStop Stop;
					Stop.Station = BestStation;

					FString RuleStr;
					StopObj->TryGetStringField(TEXT("rule"), RuleStr);
					double Duration = 0.0;
					StopObj->TryGetNumberField(TEXT("duration"), Duration);

					Stop.DockingRuleSet.DockForDuration = Duration;
					if (RuleStr == TEXT("full") || RuleStr == TEXT("fully_load_unload"))
					{
						Stop.DockingRuleSet.DockingDefinition = ETrainDockingDefinition::TDD_FullyLoadUnload;
					}
					else
					{
						Stop.DockingRuleSet.DockingDefinition = ETrainDockingDefinition::TDD_LoadUnloadOnce;
					}

					NewStops.Add(Stop);
				}

				TT->SetStops(NewStops);
			}

			if (bHasSelfDriving)
			{
				TargetTrain->SetSelfDrivingEnabled(bSelfDriving);
			}

			TSharedRef<FJsonObject> Resp = MakeShared<FJsonObject>();
			Resp->SetBoolField(TEXT("ok"), true);
			Resp->SetStringField(TEXT("trainName"), TargetTrain->GetTrainName().ToString());
			Resp->SetBoolField(TEXT("isSelfDriving"), TargetTrain->IsSelfDrivingEnabled());
			Resp->SetNumberField(TEXT("numStops"), TT->GetNumStops());

			FString Out;
			TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&Out);
			FJsonSerializer::Serialize(Resp, Writer);
			Result = MoveTemp(Out);
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

	FMcpToolResult ToolSetTrainSelfDriving(const TSharedPtr<FJsonObject>& Args)
	{
		UWorld* World = GetGameWorld();
		if (!World)
		{
			return {true, TEXT("{\"error\":\"no active game world\"}")};
		}

		FString TrainName;
		Args->TryGetStringField(TEXT("train_name"), TrainName);
		bool bEnable = true;
		Args->TryGetBoolField(TEXT("enabled"), bEnable);

		FString Result;
		RunOnGameThread([&World, TrainName, bEnable, &Result]()
		{
			AFGRailroadSubsystem* RS = AFGRailroadSubsystem::Get(World);
			if (!RS)
			{
				Result = TEXT("{\"error\":\"no railroad subsystem\"}");
				return;
			}

			TArray<AFGTrain*> AllTrains;
			RS->GetAllTrains(AllTrains);

			AFGTrain* TargetTrain = nullptr;
			for (AFGTrain* T : AllTrains)
			{
				if (T && IsValid(T) && T->GetTrainName().ToString().Contains(TrainName))
				{
					TargetTrain = T;
					break;
				}
			}

			if (!TargetTrain)
			{
				Result = TEXT("{\"error\":\"no matching train found\"}");
				return;
			}

			TargetTrain->SetSelfDrivingEnabled(bEnable);

			Result = FString::Printf(TEXT("{\"ok\":true,\"trainName\":\"%s\",\"isSelfDriving\":%s}"),
				*TargetTrain->GetTrainName().ToString(),
				TargetTrain->IsSelfDrivingEnabled() ? TEXT("true") : TEXT("false"));
		});
		return Result.IsEmpty() ? FMcpToolResult{true, TEXT("{\"error\":\"game thread timeout\"}")} : FMcpToolResult{false, Result};
	}

FString FMcpTools::GetToolsListJson()
{
	static const TCHAR* ToolsJsonA = LR"json([
	{"name":"get_game_info","description":"Current map name and world time.","inputSchema":{"type":"object","properties":{}}},
	{"name":"get_player_state","description":"Player position (meters), yaw, health, velocity.","inputSchema":{"type":"object","properties":{}}},
	{"name":"list_buildables","description":"List built machines/structures with class and location. Args: max (int, default 100).","inputSchema":{"type":"object","properties":{"max":{"type":"integer"}}}},
	{"name":"get_buildables_summary","description":"Histogram of all built objects grouped by class name, sorted by count.","inputSchema":{"type":"object","properties":{}}},
	{"name":"find_buildables","description":"Find buildables by class-name substring and/or radius around a point (meters). Args: name (string), near_x/near_y/near_z (numbers), radius_m (default 100), limit (default 50).","inputSchema":{"type":"object","properties":{"name":{"type":"string"},"near_x":{"type":"number"},"near_y":{"type":"number"},"near_z":{"type":"number"},"radius_m":{"type":"number"},"limit":{"type":"integer"}}}},
	{"name":"get_player_inventory","description":"Player inventory: item display names and counts, total slots.","inputSchema":{"type":"object","properties":{}}},
	{"name":"find_clipping","description":"Read-only: belts that clip anything (other belts, machines, lifts, poles, foundations, walls, the ground), found by testing a belt-sized box every 0.5 m along each belt (not the 1.2 m at each end). Args: x, y (meters, default 0,0), radius_m (default 150), limit (default 60). Returns belts, clipping, items [{x,y,z (belt start), lengthM, firstHit, clipsWith}].","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"radius_m":{"type":"number"},"limit":{"type":"integer"}}}},
	{"name":"conveyor_network","description":"Read-only: every building with a belt port (nodes: class, x, y, z, clock, paused, makes and takes per minute, storage) and every belt run between two of them (links: from and to as node numbers, to -1 when it ends loose, pieces: the belts and lifts in order). shape (bool): each belt piece also gets points, its real path every 0.5 m as [x, y, z].","inputSchema":{"type":"object","properties":{"shape":{"type":"boolean"}}}},
	{"name":"upgrade","description":"Replace a belt, lift, pipe or Miner in place with a better one, like aiming the build gun at it: same shape, its items and connections kept, the old piece refunded, the new one paid from the player's inventory. The old piece only goes once the new one stands. Args: x, y, z (meters, the old piece's spot as find_buildables gives it), query (the better piece, e.g. 'Conveyor Belt Mk.2', 'Miner Mk.2'), name (optional class filter for the old piece), radius_m (default 1), dry_run. Returns built, cost, refunded, connectionsBefore/After.","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"},"query":{"type":"string"},"name":{"type":"string"},"radius_m":{"type":"number"},"dry_run":{"type":"boolean"}},"required":["x","y","z","query"]}},
	{"name":"set_clock","description":"Set one machine's clock speed (its potential slider), like the game's own: 1-100% needs nothing, above 100% needs Power Shards and is clamped to what its shards allow. Underclock a machine that's short of input so it runs all the time at the same output. Args: x, y, z (meters, the machine's spot), percent, radius_m (default 1). Takes effect when its current cycle ends.","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"},"percent":{"type":"number"},"radius_m":{"type":"number"}},"required":["x","y","z","percent"]}},
	{"name":"set_paused","description":"Pause (or resume) every production machine (smelters, constructors, assemblers...) within radius_m of x,y,z (meters), like the machine's own standby switch. Args: x, y, z, radius_m (default 20), paused (default true).","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"},"radius_m":{"type":"number"},"paused":{"type":"boolean"}},"required":["x","y","z"]}},
	{"name":"set_recipe","description":"Set production recipe on nearest manufacturer to point by product name (localized substring). Args: x,y,z (meters), product, radius_m (default 10).","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"},"product":{"type":"string"},"radius_m":{"type":"number"}},"required":["x","y","z","product"]}},
	{"name":"get_ground_z","description":"Terrain/building surface Z (meters) at x,y via down-ward trace; hit = what it landed on. Args: x,y (meters), skip_machines (bool: see through machines, containers and belts; floors still count).","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"skip_machines":{"type":"boolean"}},"required":["x","y"]}},
	{"name":"resource_node","description":"Inspect nearest resource node: occupied flag, fix_miner assigns the node to a nearby spawned miner (vanilla SetResourceNode path). Args: x, y (meters), radius_m (default 40), clear_occupied (bool), fix_miner (bool), step (int, diagnostics).","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"radius_m":{"type":"number"},"clear_occupied":{"type":"boolean"},"fix_miner":{"type":"boolean"}},"required":["x","y"]}},
	{"name":"get_resource_nodes","description":"Resource nodes: resource name, purity (Impure/Normal/Pure), kind (node, or deposit: hand-mining only, no Miner), location in meters. Args: limit (default 60).","inputSchema":{"type":"object","properties":{"limit":{"type":"integer"}}}},
	{"name":"list_recipes","description":"Game crafting/build recipes (products + ingredients with display names; buildable recipes marked with hologram class). Args: item (substring filter on product names, e.g. 'conveyor'), limit (default 40).","inputSchema":{"type":"object","properties":{"item":{"type":"string"},"limit":{"type":"integer"}}}},
	{"name":"teleport_player","description":"Teleport the player to x,y,z in meters.","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"}},"required":["x","y","z"]}},
	{"name":"lightweight_convert","description":"Convert lightweight instanced buildables (foundations!) into real actors within radius of a point.","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"},"radius_m":{"type":"number"}},"required":["x","y","z"]}},
	{"name":"lightweight_list","description":"List lightweight instanced buildables (foundations/walls) near x,y within radius_m: class, index, position.","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"},"radius_m":{"type":"number"}},"required":["x","y"]}},
	{"name":"lightweight_remove","description":"Remove lightweight instanced buildables near x,y within radius_m (cleanup).","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"},"radius_m":{"type":"number"}},"required":["x","y"]}},
	{"name":"spawn_buildable","description":"Spawn a buildable class directly (for special classes with no build recipe, e.g. Build_Hub_C). Args: query (exact class name preferred), x,y,z (meters), yaw (deg).","inputSchema":{"type":"object","properties":{"query":{"type":"string"},"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"},"yaw":{"type":"number"}},"required":["query"]}},
	{"name":"move_buildable","description":"Move the nearest buildable whose class contains 'name' (from near_x/y/z within radius_m) to x,y,z. Useful for relocating stasis-parked buildables. Args: name, near_x,near_y,near_z, radius_m, x,y,z.","inputSchema":{"type":"object","properties":{"name":{"type":"string"},"near_x":{"type":"number"},"near_y":{"type":"number"},"near_z":{"type":"number"},"radius_m":{"type":"number"},"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"}},"required":["name","x","y","z"]}},
)json";
	static const TCHAR* ToolsJsonA2 = LR"json(
	{"name":"elevator_pay","description":"Put project parts from the player's inventory into the Space Elevator, like dropping them in by hand: only what the current phase still needs. Args: item (exact name; default every part it needs). Returns paid {item: count} and ready.","inputSchema":{"type":"object","properties":{"item":{"type":"string"}}}},
	{"name":"set_phase","description":"Set the game phase (legit advanced game rule, unlocks research trees up to that phase). Args: index (0-based phase number).","inputSchema":{"type":"object","properties":{"index":{"type":"integer"}},"required":["index"]}},
	{"name":"give_item","description":"Give items to the player inventory (or nearest storage at storage_x/y/z). Args: item (display name like 'Steel Ingot' or class), count (default 1, max 10000), optional storage_x/storage_y/storage_z.","inputSchema":{"type":"object","properties":{"item":{"type":"string"},"count":{"type":"integer"},"storage_x":{"type":"number"},"storage_y":{"type":"number"},"storage_z":{"type":"number"}},"required":["item"]}},
	{"name":"build","description":"Build through the game's hologram pipeline exactly like a player: recipe match -> hologram placement/snapping/ground adjust -> game validates (clearance, floor, materials) -> Construct. Consumes cost from player inventory. Args: query (product display name or class substring, e.g. 'Smelter', 'Foundation'), x,y,z (meters), yaw (deg), grid (number: snap x,y to world-grid cell centers, use 8 for foundations), flat_z (number meters: force the whole piece onto one absolute Z plane, level floors over uneven terrain), top_z (Conveyor Lift: absolute height in meters of the lift's other end, the build gun's second click; at a free belt end or port the lift snaps onto it, and from an output with a lower top_z it carries items down), snap (bool, default true: splitters/mergers snap onto the nearest belt; false places one on the floor), dry_run (bool: run full placement+validation, report valid/reasons WITHOUT constructing).","inputSchema":{"type":"object","properties":{"query":{"type":"string"},"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"},"yaw":{"type":"number"},"grid":{"type":"number"},"flat_z":{"type":"number"},"top_z":{"type":"number"},"snap":{"type":"boolean"},"top_turn":{"type":"number","description":"conveyor lift: turn its top opening by this many degrees (180 = back the other way)"},"at_z":{"type":"boolean","description":"aim from 3 m above z instead of 30 m: place on a chosen floor of a multi-floor building (a floor or tree higher up is ignored)"},"dry_run":{"type":"boolean"}},"required":["query","x","y","z"]}},
	{"name":"build_belt","description":"allow_clip (bool, default false): ONLY to restore a belt exactly as it was after a failed reroute; never for a new belt (no belt may clip). Lay a conveyor like a player: belt hologram snaps to OUTPUT connector near from_* and INPUT connector near to_*, game routes the spline (bends, inclines, support poles) and connects both ends itself. Args: from_x,from_y,from_z,to_x,to_y,to_z (meters), radius_m (default 6), query (belt product name, default 'Conveyor Belt Mk1'), mode ('straight' = game orthogonal build mode, only 90-degree corners; 'curve' = free spline mode; both native in-game modes), via ([{x,y,z}] meters: intermediate anchors clicked before finishing, use with curve for multi-bend runs), max_steps (default 10), dry_run (bool)). No input connector near to_*: the belt ends free on a conveyor pole (the game allows about 56 m a belt); the result's freeEnd is where the next belt of a long run starts.","inputSchema":{"type":"object","properties":{"from_x":{"type":"number"},"from_y":{"type":"number"},"from_z":{"type":"number"},"to_x":{"type":"number"},"to_y":{"type":"number"},"to_z":{"type":"number"},"radius_m":{"type":"number"},"query":{"type":"string"},"mode":{"type":"string","enum":["straight","curve"]},"via":{"type":"array","items":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"}}}},"max_steps":{"type":"integer"},"dry_run":{"type":"boolean"},"allow_clip":{"type":"boolean"}},"required":["from_x","from_y","from_z","to_x","to_y","to_z"]}},
	{"name":"build_pipe","description":"Build one pipeline like a player, from the free pipe connector near from_* to the one near to_* (both ends must snap). With no free connector at the end it stands loose on a pipeline support; start the next pipe at the returned freeEnd. Max about 56 m a pipe. Args: from_x,from_y,from_z,to_x,to_y,to_z (meters), radius_m (connector search, default 3), query (default 'Pipeline Mk.1'), dry_run.","inputSchema":{"type":"object","properties":{"from_x":{"type":"number"},"from_y":{"type":"number"},"from_z":{"type":"number"},"to_x":{"type":"number"},"to_y":{"type":"number"},"to_z":{"type":"number"},"radius_m":{"type":"number"},"query":{"type":"string"},"dry_run":{"type":"boolean"}},"required":["from_x","from_y","from_z","to_x","to_y","to_z"]}},
	{"name":"pipe_check","description":"Read-only: pipe connectors (position, direction, consumer/producer/any, connected), pipe contents and generators' fuel and water (0..1) within radius_m (default 60) of near_x,near_y.","inputSchema":{"type":"object","properties":{"near_x":{"type":"number"},"near_y":{"type":"number"},"radius_m":{"type":"number"}},"required":["near_x","near_y"]}},
	{"name":"build_many","description":"Batch build in one call: items[] where each item has the same fields as build (query,x,y,z,yaw,grid,flat_z,dry_run). Runs sequentially through the same hologram pipeline; returns per-item results plus built/failed counts.","inputSchema":{"type":"object","properties":{"items":{"type":"array","items":{"type":"object","properties":{"query":{"type":"string"},"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"},"yaw":{"type":"number"},"grid":{"type":"number"},"flat_z":{"type":"number"},"dry_run":{"type":"boolean"}},"required":["query","x","y","z"]}}},"required":["items"]}},
	{"name":"ground_grid","description":"Heights over an area in one call (planning long belts): row by row from x0,y0, nx per row. floor = terrain or foundations with machines, containers and belts seen through; top = the first thing hit (top above floor: something stands there). Args: x0,y0,x1,y1 (meters), step_m (default 4; at most 40000 samples).","inputSchema":{"type":"object","properties":{"x0":{"type":"number"},"y0":{"type":"number"},"x1":{"type":"number"},"y1":{"type":"number"},"step_m":{"type":"number"}},"required":["x0","y0","x1","y1"]}},
)json";
	static const TCHAR* ToolsJsonB = LR"json(
	{"name":"wire","description":"Run a power line like a player: wire hologram snaps between the power connector near x1,y1,z1 and the one near x2,y2,z2 (machine<->pole or pole<->pole), then verifies both ends share one power circuit. Fair play: refuses a line longer than the game allows (wireMaxM in power_check) or to a connector with no free slot (a Power Pole Mk.1 takes 4 wires). Args: x1,y1,z1,x2,y2,z2 (meters), r1,r2 search radius m.","inputSchema":{"type":"object","properties":{"x1":{"type":"number"},"y1":{"type":"number"},"z1":{"type":"number"},"x2":{"type":"number"},"y2":{"type":"number"},"z2":{"type":"number"},"r1":{"type":"number"},"r2":{"type":"number"}},"required":["x1","y1","z1","x2","y2","z2"]}},
	{"name":"wire_chain","description":"Auto power line between two connectors: spawns vanilla power poles every spacing_m (default 25) along the straight line and wires pole<->pole with native Connect(); reuses existing connectors on the way. Fair play: no span longer than the game allows. Args: x1,y1,z1,x2,y2,z2 (meters), r1,r2 search radius m, spacing_m.","inputSchema":{"type":"object","properties":{"x1":{"type":"number"},"y1":{"type":"number"},"z1":{"type":"number"},"x2":{"type":"number"},"y2":{"type":"number"},"z2":{"type":"number"},"r1":{"type":"number"},"r2":{"type":"number"},"spacing_m":{"type":"number"}},"required":["x1","y1","z1","x2","y2","z2"]}},
	{"name":"get_machine_status","description":"Factories near point: class, location, current recipe products, connections (in/out, connected, item on output, peer: the factory at the far end through belts and lifts), producing, productivity (0-1), hasPower, storedItems for storage; noPower is true when the No Power game setting is on. Args: near_x,near_y,near_z,radius_m (default 50), class substring filter, limit (default 15).","inputSchema":{"type":"object","properties":{"near_x":{"type":"number"},"near_y":{"type":"number"},"near_z":{"type":"number"},"radius_m":{"type":"number"},"class":{"type":"string"},"limit":{"type":"integer"}},"required":["near_x","near_y","near_z"]}},
	{"name":"get_progress","description":"What the player can do now: fairPlay flag, gameSettings (noBuildCost, noPower), activeMilestone, milestoneCost (item, need, paid at the HUB), elevator (phase, cost: item/need/paid for the Space Elevator phase being worked toward), unlockedBuildings, unlockedItemRecipes, inventory (item: count), power (generators, running, availableMW, usedMW). In fair play, building refuses what is locked or unaffordable and says what is needed. Args: filter (optional name substring for the unlock lists).","inputSchema":{"type":"object","properties":{"filter":{"type":"string"}}}},
	{"name":"todo","description":"The game's To Do list (the player's shopping list): put buildings (or parts such as Cable) on it so the game itself shows the total materials and what the player already has. mode: add (default, adds amount), ensure (raise to at least amount, for repeat requests), remove (take amount off, e.g. once built) or list. items: [{query: building or part name, amount}]. Locked buildings can't go on the list (say what unlocks them instead). Returns changed entries, the list and its totalCost.","inputSchema":{"type":"object","properties":{"mode":{"type":"string","enum":["add","ensure","remove","list"]},"items":{"type":"array","items":{"type":"object","properties":{"query":{"type":"string"},"amount":{"type":"integer"}},"required":["query"]}}}}},
	{"name":"get_chat_messages","description":"In-game chat after since_id, oldest first: id, sender, text, type (player, custom for bots, system, ada), worldTimeSeconds. Poll every few seconds. Args: since_id (default 0), limit (default 50).","inputSchema":{"type":"object","properties":{"since_id":{"type":"integer"},"limit":{"type":"integer"}}}},
	{"name":"send_chat_message","description":"Post a chat message that every player sees. Args: sender (a bot name), text.","inputSchema":{"type":"object","properties":{"sender":{"type":"string"},"text":{"type":"string"}},"required":["sender","text"]}},
	{"name":"hands","description":"Early game: the player's hands, working near the player (mining within 300 m) at the player's own pace, one job at a time. action: mine (hand-mine the nearest free solid node of resource, count actions, about 1 s each, ore goes to the player's inventory; near_x/near_y pick a node), craft (make item at a Crafting Bench or Equipment Workshop built within 100 m, count crafts, each takes the recipe's manual craft time and uses the player's ingredients), status, stop. Returns the job: done, total, gained, secondsLeft, stopped (why it ended early).","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["mine","craft","status","stop"]},"item":{"type":"string"},"resource":{"type":"string"},"count":{"type":"integer"},"near_x":{"type":"number"},"near_y":{"type":"number"}}}},
)json";
	static const TCHAR* ToolsJsonB2 = LR"json(
	{"name":"list_storages","description":"Storage containers (and other storages): class, location in meters, items held. Args: near_x/near_y/near_z + radius_m (default 200) to look near a point, include_empty (default false), limit (default 25, max 200).","inputSchema":{"type":"object","properties":{"near_x":{"type":"number"},"near_y":{"type":"number"},"near_z":{"type":"number"},"radius_m":{"type":"number"},"include_empty":{"type":"boolean"},"limit":{"type":"integer"}}}},
	{"name":"milestones","description":"HUB milestones: name, tier, done, cost (item, need, paid). Args: tier (optional number).","inputSchema":{"type":"object","properties":{"tier":{"type":"integer"}}}},
	{"name":"stash","description":"Put the player's inventory (not equipment or hand slots) into storage containers within radius_m (default 30, max 300) of near_x/near_y/near_z (meters; default the player), like moving stacks across by hand: containers already holding an item first, then the nearest. keep: item names to keep. Returns moved and left (didn't fit) per item, storagesUsed. take: [{item, count}] instead moves items the other way, from those containers (nearest first) into the player's inventory; returns taken and short.","inputSchema":{"type":"object","properties":{"take":{"type":"array","items":{"type":"object","properties":{"item":{"type":"string"},"count":{"type":"integer"}}}},"near_x":{"type":"number"},"near_y":{"type":"number"},"near_z":{"type":"number"},"radius_m":{"type":"number"},"keep":{"type":"array","items":{"type":"string"}}}}},
	{"name":"portable_miner","description":"Portable Miners near the player (within 300 m). mode: place (uses one Portable Miner from the player's inventory on the nearest free solid node of resource with no miner on it; near_x/near_y pick the spot), collect (move what the miners near the player hold into the player's inventory), pickup (pick up the portable miners within 6 m of near_x/near_y: their ore and the Portable Miner go to the player, freeing the node), list (default). Returns portableMiners: resource, x, y, holds, producing.","inputSchema":{"type":"object","properties":{"mode":{"type":"string","enum":["place","collect","pickup","list"]},"resource":{"type":"string"},"near_x":{"type":"number"},"near_y":{"type":"number"}}}},
	{"name":"load_game","description":"Open a save by its file name (without .sav), from the main menu or in game, like the game's Load. The world reloads right after; poll get_game_info until mapName is not the menu. Args: name.","inputSchema":{"type":"object","properties":{"name":{"type":"string"}},"required":["name"]}},
	{"name":"save_game","description":"Save the running game to a named save file, like the game's own Save. Used before closing the game. Args: name (letters, digits, space, _ or -), or status=true to ask whether the save is still being written (pending).","inputSchema":{"type":"object","properties":{"name":{"type":"string"},"status":{"type":"boolean"}}}},
	{"name":"notify_player","description":"Tell the player something in game: a pop-up the player closes with OK, and/or a chat line. Use when a job is blocked and the player must act (unlock something, bring materials, add power). Args: message (required), title, sender (chat name), popup (default true), chat (default true).","inputSchema":{"type":"object","properties":{"message":{"type":"string"},"title":{"type":"string"},"sender":{"type":"string"},"popup":{"type":"boolean"},"chat":{"type":"boolean"}},"required":["message"]}},
	{"name":"power_check","description":"Power diagnostics near point: generators (canStart, capacity MW) and consumers actual vs target consumption MW (0 actual = unpowered or idle), power poles nearby (powered = on a circuit with a running generator), each socket's free wire slots, and wireMaxM (longest power line allowed). Args: near_x,near_y,radius_m.","inputSchema":{"type":"object","properties":{"near_x":{"type":"number"},"near_y":{"type":"number"},"radius_m":{"type":"number"}},"required":["near_x","near_y"]}},
	{"name":"dismantle","description":"Dismantle nearest buildable to x,y,z within radius_m (optional name substring filter). Refunds like the build gun: its cost and what it holds go into the player's inventory (refuses if they don't fit). Args: x,y,z,radius_m,name,apply (default true; false = preview target only),force (hard-destroy if the game event leaves the actor alive).","inputSchema":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"z":{"type":"number"},"radius_m":{"type":"number"},"name":{"type":"string"},"apply":{"type":"boolean"},"force":{"type":"boolean"}},"required":["x","y","z"]}}
])json";
	static const TCHAR* ToolsJsonRailroad = LR"json(
	,{"name":"list_trains","description":"List all trains on the railroad network: train name, self-driving status, vehicles, current stop, and configured timetable stops with rules and wait durations. Args: limit (default 50).","inputSchema":{"type":"object","properties":{"limit":{"type":"integer"}}}},
	{"name":"set_train_timetable","description":"Configure timetable and self-driving status of a train. Target train by train_name or near locomotive coords. Stops: array of { station_name, near_x/y/z, rule ('once'|'full'), duration (seconds) }. Toggle self_driving (bool).","inputSchema":{"type":"object","properties":{"train_name":{"type":"string"},"near_x":{"type":"number"},"near_y":{"type":"number"},"near_z":{"type":"number"},"radius_m":{"type":"number"},"self_driving":{"type":"boolean"},"stops":{"type":"array","items":{"type":"object","properties":{"station_name":{"type":"string"},"near_x":{"type":"number"},"near_y":{"type":"number"},"near_z":{"type":"number"},"rule":{"type":"string","enum":["once","full"]},"duration":{"type":"number"}}}}}}},
	{"name":"set_train_self_driving","description":"Enable or disable self-driving for a specific train by name. Args: train_name (string), enabled (bool, default true).","inputSchema":{"type":"object","properties":{"train_name":{"type":"string"},"enabled":{"type":"boolean"}},"required":["train_name"]}}
)json";
	FString BStr = (FString(ToolsJsonB) + FString(ToolsJsonB2)).TrimEnd();
	if (BStr.EndsWith(TEXT("]"))) {
		BStr.LeftChopInline(1);
	}
	return FString(ToolsJsonA) + FString(ToolsJsonA2) + BStr + FString(ToolsJsonRailroad) + TEXT("]");
}

FMcpToolResult FMcpTools::Call(const FString& ToolName, const FString& ParamsJson)
{
	const TSharedPtr<FJsonObject> Args = ParseArgs(ParamsJson);

	// Fair play: tools that hand out items, skip the tech tree or move the player are off.
	static const TCHAR* CheatTools[] = { TEXT("give_item"), TEXT("spawn_buildable"), TEXT("teleport_player"),
		TEXT("set_phase"), TEXT("move_buildable"), TEXT("construct_test") };
	if (GFairPlay)
	{
		for (const TCHAR* C : CheatTools)
		{
			if (ToolName == C)
			{
				return {true, FString::Printf(TEXT("{\"error\":\"%s is off in fair play (mcp.ini fair_play=false turns fair play off)\"}"), C)};
			}
		}
	}
	if (ToolName == TEXT("milestones"))
	{
		return ToolMilestones(Args);
	}
	if (ToolName == TEXT("get_progress"))
	{
		return ToolGetProgress(Args);
	}
	if (ToolName == TEXT("notify_player"))
	{
		return ToolNotifyPlayer(Args);
	}
	if (ToolName == TEXT("get_chat_messages"))
	{
		return ToolGetChatMessages(Args);
	}
	if (ToolName == TEXT("send_chat_message"))
	{
		return ToolSendChatMessage(Args);
	}
	if (ToolName == TEXT("hands"))
	{
		return ToolHands(Args);
	}
	if (ToolName == TEXT("stash"))
	{
		return ToolStash(Args);
	}
	if (ToolName == TEXT("portable_miner"))
	{
		return ToolPortableMiner(Args);
	}
	if (ToolName == TEXT("load_game"))
	{
		return ToolLoadGame(Args);
	}
	if (ToolName == TEXT("save_game"))
	{
		return ToolSaveGame(Args);
	}
	if (ToolName == TEXT("todo"))
	{
		return ToolTodo(Args);
	}

	if (ToolName == TEXT("get_game_info"))
	{
		FString Result;
		if (!RunOnGameThread([&Result]()
			{
				UWorld* World = GetGameWorld();
				Result = World
					? FString::Printf(TEXT("{\"mapName\":\"%s\",\"worldTimeSeconds\":%.1f}"), *World->GetMapName(), World->GetTimeSeconds())
					: FString(TEXT("{\"error\":\"no active game world\"}"));
			}))
		{
			return {true, TEXT("{\"error\":\"game thread timeout\"}")};
		}
		return {false, Result};
	}
	if (ToolName == TEXT("get_player_state"))
	{
		return ToolGetPlayerState();
	}
	if (ToolName == TEXT("list_buildables"))
	{
		return ToolListBuildables(Args);
	}
	if (ToolName == TEXT("get_buildables_summary"))
	{
		return ToolBuildablesSummary();
	}
	if (ToolName == TEXT("find_buildables"))
	{
		return ToolFindBuildables(Args);
	}
	if (ToolName == TEXT("get_player_inventory"))
	{
		return ToolPlayerInventory();
	}
	if (ToolName == TEXT("list_storages"))
	{
		return ToolListStorages(Args);
	}
	if (ToolName == TEXT("resource_node"))
	{
		return ToolResourceNode(Args);
	}
	if (ToolName == TEXT("get_resource_nodes"))
	{
		return ToolResourceNodes(Args);
	}
	if (ToolName == TEXT("list_recipes"))
	{
		return ToolListRecipes(Args);
	}
	if (ToolName == TEXT("set_paused"))
	{
		return ToolSetPaused(Args);
	}
	if (ToolName == TEXT("find_clipping"))
	{
		return ToolFindClipping(Args);
	}
	if (ToolName == TEXT("conveyor_network"))
	{
		return ToolConveyorNetwork(Args);
	}
	if (ToolName == TEXT("upgrade"))
	{
		return ToolUpgrade(Args);
	}
	if (ToolName == TEXT("elevator_pay"))
	{
		return ToolElevatorPay(Args);
	}
	if (ToolName == TEXT("set_clock"))
	{
		return ToolSetClock(Args);
	}
	if (ToolName == TEXT("set_recipe"))
	{
		return ToolSetRecipe(Args);
	}
	if (ToolName == TEXT("ground_grid"))
	{
		return ToolGroundGrid(Args);
	}
	if (ToolName == TEXT("get_ground_z"))
	{
		return ToolGroundZ(Args);
	}
	if (ToolName == TEXT("build_many"))
		return ToolBuildMany(Args);
	if (ToolName == TEXT("build_pipe"))
		return ToolBuildPipe(Args);
	if (ToolName == TEXT("pipe_check"))
		return ToolPipeCheck(Args);
	if (ToolName == TEXT("build_belt"))
	{
		return ToolBuildBelt(Args);
	}
	if (ToolName == TEXT("power_check"))
		return ToolPowerCheck(Args);
	if (ToolName == TEXT("wire"))
		return ToolWire(Args);
	if (ToolName == TEXT("wire_chain"))
		return ToolWireChain(Args);
	if (ToolName == TEXT("get_machine_status"))
	{
		return ToolMachineStatus(Args);
	}
	if (ToolName == TEXT("give_item"))
	{
		return ToolGiveItem(Args);
	}
	if (ToolName == TEXT("build"))
	{
		return ToolBuild(Args);
	}
	if (ToolName == TEXT("dismantle"))
	{
		return ToolDismantle(Args);
	}
	if (ToolName == TEXT("teleport_player"))
	{
		return ToolTeleportPlayer(Args);
	}
	if (ToolName == TEXT("lightweight_convert"))
	{
		return ToolLightweightConvert(Args);
	}
	if (ToolName == TEXT("lightweight_list"))
	{
		return ToolLightweightList(Args);
	}
	if (ToolName == TEXT("lightweight_remove"))
	{
		return ToolLightweightRemove(Args);
	}
	if (ToolName == TEXT("construct_test"))
	{
		return ToolConstructTest(Args);
	}
	if (ToolName == TEXT("spawn_buildable"))
	{
		return ToolSpawnBuildable(Args);
	}
	if (ToolName == TEXT("move_buildable"))
	{
		return ToolMoveBuildable(Args);
	}
	if (ToolName == TEXT("set_phase"))
	{
		return ToolSetPhase(Args);
	}
	if (ToolName == TEXT("list_trains"))
	{
		return ToolListTrains(Args);
	}
	if (ToolName == TEXT("set_train_timetable"))
	{
		return ToolSetTrainTimetable(Args);
	}
	if (ToolName == TEXT("set_train_self_driving"))
	{
		return ToolSetTrainSelfDriving(Args);
	}

	FMcpToolResult Unknown;
	Unknown.bIsError = true;
	Unknown.Text = FString::Printf(TEXT("{\"error\":\"unknown tool: %s\"}"), *ToolName);
	return Unknown;
}

void FMcpTools::SetFairPlay(bool bOn)
{
	GFairPlay = bOn;
}

bool FMcpTools::IsFairPlay()
{
	return GFairPlay;
}
