Name:      aws-connect
Version:   0.4.61
Release:   1%{?dist}
Summary:   AWS Connect
License:   AGPL-3.0-only
URL:       https://github.com/NyxAidios/AWS-Connect
Source0:   %{name}-%{version}.tar.gz
BuildArch: noarch

BuildRequires: python3-devel >= 3.12
BuildRequires: python3-setuptools
BuildRequires: python3-wheel
BuildRequires: python3-build
BuildRequires: python3-pytest
BuildRequires: python3-boto3
BuildRequires: python3-botocore
%if 0%{?suse_version}
BuildRequires: hicolor-icon-theme
BuildRequires: python-rpm-macros
BuildRequires: python3-installer
BuildRequires: python3-PyQt6
Requires:      hicolor-icon-theme
Requires:      python3-PyQt6
%else
BuildRequires: python3-pip
BuildRequires: pyproject-rpm-macros
BuildRequires: python3-pyqt6
%{?python_disable_dependency_generator}
Requires:      python3-pyqt6
%endif
Requires:      python3 >= 3.12
Requires:      python3-botocore
Requires:      python3-boto3

%description
A GUI for easily performing common tasks with AWS resources.

%prep
%autosetup

%build
%if 0%{?suse_version}
python3 -m build --wheel --no-isolation
%else
%pyproject_wheel
%endif

%install
%if 0%{?suse_version}
python3 -m installer --destdir "%{buildroot}" --prefix "%{_prefix}" dist/*.whl
%else
%pyproject_install
%pyproject_save_files aws_connect
%endif

install -Dm0644 aws_connect/project/assets/desktop/aws-connect.desktop \
    %{buildroot}%{_datadir}/applications/aws-connect.desktop
python3 - <<'PY'
from pathlib import Path
from shutil import copyfile

source = Path("aws_connect/project/assets/icons/hicolor")
icons = sorted(source.glob("*/apps/aws-connect.png"))
if not icons:
    raise FileNotFoundError(source)
icons.append(source / "scalable/apps/aws-connect.svg")
target = Path("%{buildroot}%{_datadir}/icons/hicolor")
for icon in icons:
    destination = target / icon.relative_to(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    copyfile(icon, destination)
    destination.chmod(0o644)
PY

%check
export QT_QPA_PLATFORM=offscreen
export AWS_CONNECT_RPM_BUILDROOT="%{buildroot}"
unset PYTHONPATH
mkdir -p "%{_topdir}/test-results"
%if 0%{?suse_version}
PYTHONPATH="%{buildroot}%{python3_sitelib}" PYTHONDONTWRITEBYTECODE=1 \
    python3 -P -m pytest tests --verbose --junitxml="%{_topdir}/test-results/pytest-results.xml"
%else
%pytest tests --verbose --junitxml="%{_topdir}/test-results/pytest-results.xml"
%endif

%if 0%{?suse_version}
%files
%{python3_sitelib}/aws_connect/
%{python3_sitelib}/aws_connect-%{version}.dist-info/
%else
%files -f %{pyproject_files}
%endif
%license LICENSE.md
%{_bindir}/aws-connect
%{_datadir}/applications/aws-connect.desktop
%{_datadir}/icons/hicolor/*/apps/aws-connect.png
%{_datadir}/icons/hicolor/scalable/apps/aws-connect.svg

%changelog
* Fri Jan 01 2027 AWS Connect <41898282+github-actions[bot]@users.noreply.github.com> - 0.4.61-1
- See https://github.com/NyxAidios/AWS-Connect/releases for release notes.
