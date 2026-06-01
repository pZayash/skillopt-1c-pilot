"""Dataloader для skillopt/datasets/1c-query-rule/split/."""

from __future__ import annotations

import glob
import json
import os

from skillopt.datasets.base import SplitDataLoader


class OneCQueryRuleDataLoader(SplitDataLoader):
    """Каждый кейс — отдельный ``query-rule-NNNN.json`` в split/{train,val,test}/."""

    def load_split_items(self, split_path: str) -> list[dict]:
        paths = sorted(glob.glob(os.path.join(split_path, "query-rule-*.json")))
        if not paths:
            paths = sorted(glob.glob(os.path.join(split_path, "*.json")))
        if not paths:
            raise FileNotFoundError(f"No case JSON in {split_path}")
        items: list[dict] = []
        for path in paths:
            with open(path, encoding="utf-8") as f:
                item = json.load(f)
            if not isinstance(item, dict):
                raise ValueError(f"Expected object in {path}, got {type(item).__name__}")
            items.append(item)
        return items
