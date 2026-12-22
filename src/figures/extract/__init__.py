"""Stage 1: figures cut out of a paper file and saved next to its data (no AI)."""
from src.figures.extract.extract import extract_figures, figures_dir, save_figures
from src.figures.extract.figure import Figure

__all__ = ["Figure", "extract_figures", "figures_dir", "save_figures"]
