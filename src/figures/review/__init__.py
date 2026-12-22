"""Stage 3: whether a figure fact needs a human (Layer 8 gate)."""
from src.figures.review.review import conflicting_fact, corroborating_fact, review_required

__all__ = ["conflicting_fact", "corroborating_fact", "review_required"]
