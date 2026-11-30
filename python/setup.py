"""Build hook for the composeio distribution.

All metadata lives in pyproject.toml. This file exists only to leave a few
demo MODULES out of the built distribution: setuptools can exclude whole
packages and data files from configuration, but not a single module inside a
package that ships. The demos stay in the source repository.
"""
from setuptools import setup
from setuptools.command.build_py import build_py

# (package, module) pairs that are not shipped.
EXCLUDED_MODULES = {
    ("composeio.render", "demo"),
    ("composeio.render.dom", "server"),
    ("composeio.render.dom", "demo_composeserver"),
}


class BuildPyWithoutDemos(build_py):
    def find_package_modules(self, package, package_dir):
        modules = super().find_package_modules(package, package_dir)
        return [m for m in modules if (m[0], m[1]) not in EXCLUDED_MODULES]


setup(cmdclass={"build_py": BuildPyWithoutDemos})
