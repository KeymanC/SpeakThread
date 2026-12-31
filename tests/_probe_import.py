import sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'backend'))
import common, models
print('A1:', common.MODELS_DIR, 'A2:', models.MODELS_DIR, 'same:', common.MODELS_DIR is models.MODELS_DIR)
common.MODELS_DIR = Path('C:/zzz')
print('B1:', common.MODELS_DIR, 'B2:', models.MODELS_DIR, 'same:', common.MODELS_DIR is models.MODELS_DIR)
print('models.MD == C:/zzz:', models.MODELS_DIR == Path('C:/zzz'))
print('models.MD is common.MD:', models.MODELS_DIR is common.MODELS_DIR)