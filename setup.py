from pathlib import Path
from shutil import copyfile

from setuptools import find_packages, setup
from setuptools.command.build_py import build_py

ROOT = Path(__file__).resolve().parent
DOCUMENTS = ("README.md", "INSTALLATION.md", "CONFIGURATION.md", "AWS_PERMISSIONS.md", "LICENSE.md")


class BuildPyWithDocs(build_py):
    def _documentation_mapping(self):
        mapping = {}
        for name in DOCUMENTS:
            source = ROOT / name
            if not source.is_file():
                raise FileNotFoundError(source)
            target = Path(self.build_lib) / "aws_connect" / "docs" / name
            mapping[str(target)] = str(source)
        return mapping

    def run(self):
        documents = self._documentation_mapping()
        super().run()
        if self.editable_mode or self.dry_run:
            return
        for target, source in documents.items():
            destination = Path(target)
            destination.parent.mkdir(parents=True, exist_ok=True)
            copyfile(source, destination)

    def get_outputs(self, include_bytecode=True):
        return list(
            dict.fromkeys(
                [
                    *super().get_outputs(include_bytecode),
                    *self._documentation_mapping(),
                ]
            )
        )

    def get_output_mapping(self):
        return {**super().get_output_mapping(), **self._documentation_mapping()}

    def get_source_files(self):
        self._documentation_mapping()
        return list(dict.fromkeys([*super().get_source_files(), *DOCUMENTS]))


packages = find_packages()

setup(
    name="aws-connect",
    version="0.4.47",
    description="AWS Connect GUI app",
    license="AGPL-3.0-only",
    license_files=["LICENSE.md"],
    python_requires=">=3.12",
    packages=packages,
    include_package_data=True,
    exclude_package_data={"aws_connect": ["project/*"]},
    cmdclass={"build_py": BuildPyWithDocs},
    entry_points={
        "console_scripts": [
            "aws-connect=aws_connect:main",
        ]
    },
    install_requires=[
        "PyQt6",
        "boto3",
        "botocore",
    ],
    extras_require={
        "dev": ["black>=26.5.1,<27", "ruff==0.17.8"],
        "login": ["boto3[crt]>=1.41.0"],
        "test": ["pytest>=7", "pytest-cov>=4", "setuptools>=64.0"],
    },
)
