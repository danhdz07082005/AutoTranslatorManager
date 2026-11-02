from typing import Dict, Any, Type, Union, List, Callable
from atm.core.engines.base import BaseExtractor, BaseInjector, BaseAuditor
from atm.core.engines.protocol import EngineDefinition, EngineCapabilities
from atm.core.engines.unity import UnityEngineStrategy
from atm.core.engines.rpgmaker import RPGMakerEngineStrategy
from atm.core.engines.renpy import RenPyEngineStrategy
from atm.core.engines.bakin_engine import BakinEngineStrategy
from atm.core.engines.default import DefaultEngineStrategy


class EngineRegistry:
    _extractors: Dict[str, Type[BaseExtractor]] = {}
    _injectors: Dict[str, Type[BaseInjector]] = {}
    _auditors: Dict[str, Type[BaseAuditor]] = {}
    _engines: Dict[str, EngineDefinition] = {}
    _engines_normalized: Dict[str, EngineDefinition] = {}

    @classmethod
    def register(cls, engine_name: str, extractor: Type[BaseExtractor], injector: Type[BaseInjector], auditor: Type[BaseAuditor]):
        """Legacy registration for IR extractor/injector/auditor."""
        cls._extractors[engine_name] = extractor
        cls._injectors[engine_name] = injector
        cls._auditors[engine_name] = auditor

    @classmethod
    def register_engine(cls, name_or_names: Union[str, List[str]], engine: EngineDefinition):
        """Register an EngineDefinition strategy."""
        names = [name_or_names] if isinstance(name_or_names, str) else name_or_names
        for name in names:
            cls._engines[name] = engine
            cls._engines_normalized[name.strip().casefold()] = engine

    @classmethod
    def get_engine(cls, engine_name: str) -> EngineDefinition:
        """Retrieve the registered EngineDefinition or a fallback DefaultEngineStrategy in O(1)."""
        name = engine_name or "Unknown"
        if name in cls._engines:
            return cls._engines[name]
        norm = name.strip().casefold()
        if norm in cls._engines_normalized:
            return cls._engines_normalized[norm]
        if "unity" in norm:
            return cls._engines_normalized.get("unity", DefaultEngineStrategy(name))
        if "rpg" in norm and "maker" in norm:
            return cls._engines_normalized.get("rpg maker", DefaultEngineStrategy(name))
        if "renpy" in norm or "ren'py" in norm:
            return cls._engines_normalized.get("renpy", DefaultEngineStrategy(name))
        if "bakin" in norm:
            return cls._engines_normalized.get("bakin", DefaultEngineStrategy(name))
        return DefaultEngineStrategy(name)

    @classmethod
    def get_extractor(cls, engine_name: str, game_dir: str) -> BaseExtractor:
        ext = cls._extractors.get(engine_name)
        if ext:
            return ext(game_dir)
        raise ValueError(f"No extractor registered for {engine_name}")

    @classmethod
    def get_injector(cls, engine_name: str, game_dir: str) -> BaseInjector:
        inj = cls._injectors.get(engine_name)
        if inj:
            return inj(game_dir)
        raise ValueError(f"No injector registered for {engine_name}")

    @classmethod
    def get_auditor(cls, engine_name: str) -> BaseAuditor:
        aud = cls._auditors.get(engine_name)
        if aud:
            return aud()
        raise ValueError(f"No auditor registered for {engine_name}")


# Auto-register built-in engine strategies
unity_strategy = UnityEngineStrategy()
EngineRegistry.register_engine(
    ["Unity Mono", "Unity IL2CPP", "Unity", "Unity (Mono)", "Unity (IL2CPP)", "Unity (BepInEx)"],
    unity_strategy,
)

rpgmaker_strategy = RPGMakerEngineStrategy()
EngineRegistry.register_engine([
    "RPG Maker", "RPGMaker", "RPG Maker MV", "RPG Maker MZ", 
    "RPG Maker XP", "RPG Maker VX", "RPG Maker VX Ace", "RPG Maker MV/MZ"
], rpgmaker_strategy)

renpy_strategy = RenPyEngineStrategy()
EngineRegistry.register_engine(["RenPy", "Ren'Py"], renpy_strategy)

bakin_strategy = BakinEngineStrategy()
EngineRegistry.register_engine(["Bakin", "RPG Bakin"], bakin_strategy)

# Load built-in engines for legacy IR extractors
try:
    import atm.core.engines.bakin  # noqa
except ImportError:
    pass