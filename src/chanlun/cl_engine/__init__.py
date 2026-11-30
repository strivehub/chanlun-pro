"""
chanlun.cl_engine —— 开源缠论引擎的域实现包

各业务域以 Mixin 形式实现，由 chanlun.cl_opensource.CL 组合（组合根留在
cl_opensource.py，保证 CL.__module__ 及既有导入契约不变）。
公共入口仍是 chanlun.cl_opensource；本包不对外独立承诺稳定性。
"""
