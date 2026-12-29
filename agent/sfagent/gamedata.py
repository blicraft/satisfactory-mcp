"""Small table of early-game production data shared by the pretend game and the macros.

Rates are items per minute at 100% clock speed (standard recipes). This is a
stopgap: for real production math, use Satisfactory Modeler through its MCP
bridge, as planned.
"""

PURITY_RATE = {"Impure": 30.0, "Normal": 60.0, "Pure": 120.0}  # Miner Mk.1, items/min
BELT_RATE = {"Build_ConveyorBeltMk1_C": 60.0}

# product -> (machine class, inputs per min, outputs per min)
RECIPES: dict[str, tuple[str, dict[str, float], dict[str, float]]] = {
    "Iron Ingot": ("Build_SmelterMk1_C", {"Iron Ore": 30}, {"Iron Ingot": 30}),
    "Copper Ingot": ("Build_SmelterMk1_C", {"Copper Ore": 30}, {"Copper Ingot": 30}),
    "Iron Plate": ("Build_ConstructorMk1_C", {"Iron Ingot": 30}, {"Iron Plate": 20}),
    "Iron Rod": ("Build_ConstructorMk1_C", {"Iron Ingot": 15}, {"Iron Rod": 15}),
    "Screw": ("Build_ConstructorMk1_C", {"Iron Rod": 10}, {"Screw": 40}),
    "Wire": ("Build_ConstructorMk1_C", {"Copper Ingot": 15}, {"Wire": 30}),
    "Cable": ("Build_ConstructorMk1_C", {"Wire": 60}, {"Cable": 30}),
    "Concrete": ("Build_ConstructorMk1_C", {"Limestone": 45}, {"Concrete": 15}),
    # Later tiers and MAM research (single-input recipes the line builder can chain):
    "Copper Sheet": ("Build_ConstructorMk1_C", {"Copper Ingot": 20}, {"Copper Sheet": 10}),
    "Caterium Ingot": ("Build_SmelterMk1_C", {"Caterium Ore": 45}, {"Caterium Ingot": 15}),
    "Quickwire": ("Build_ConstructorMk1_C", {"Caterium Ingot": 12}, {"Quickwire": 60}),
    "Quartz Crystal": ("Build_ConstructorMk1_C", {"Raw Quartz": 37.5}, {"Quartz Crystal": 22.5}),
    "Silica": ("Build_ConstructorMk1_C", {"Raw Quartz": 22.5}, {"Silica": 37.5}),
}
RAW_RESOURCES = {"Iron Ore", "Copper Ore", "Limestone", "Coal", "Caterium Ore", "Raw Quartz", "Sulfur"}
MACHINE_NAMES = {"Build_SmelterMk1_C": "Smelter", "Build_ConstructorMk1_C": "Constructor"}
