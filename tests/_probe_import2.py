import sys
sys.path.insert(0, 'backend')
# 纯 Python 对照：不 import 项目代码
import types
m1 = types.ModuleType('m1')
m1.x = 1
import importlib
spec = importlib.util.find_spec('m1')
print('spec found:', spec)
# 对照：用 exec 模拟 from common import
import common
common.X_TEST = 'real'
import models
models.__dict__['X_TEST'] = 'probe'
print('common.X_TEST:', common.X_TEST)
print('models.X_TEST:', models.__dict__.get('X_TEST'))
print('models.MODELS_DIR:', models.MODELS_DIR)
print('common.MODELS_DIR:', common.MODELS_DIR)
print('same:', models.MODELS_DIR is common.MODELS_DIR)