from setuptools import setup, find_packages

setup(
    name="opencivil",
    version="0.8.30",
    description="A parametric 3D structural analysis API and GUI",
    author="Shaikh Ahmed Azad",
    packages=find_packages(),
    install_requires=[
        "numpy",
        "scipy",
        "PyQt6", 
        "requests",
        "cryptography",
        "openseespy==3.8.0.0",
        'openseespywin==3.8.0.0; sys_platform == "win32"',
    ],
    entry_points={
        'console_scripts': [
            'opencivil=core.cli:start_terminal',
            'opencivil_gui=app.startup:run_startup',
        ],
    },
)
