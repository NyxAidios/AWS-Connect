#!/bin/bash
# Helper script for local RPM building and version management

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

show_help() {
    cat << EOF
aws-connect Build Helper

Usage: $(basename "$0") [command]

Commands:
    sync-version    Sync version from __version__.py to spec file
    build-local     Build RPM locally for current system
    build-all       Build RPMs for Fedora 44, 45, and Rawhide using containers
    clean           Clean build artifacts
    version         Show current version
    help            Show this help message

Examples:
    $(basename "$0") sync-version
    $(basename "$0") build-local
    $(basename "$0") build-all

EOF
}

sync_version() {
    echo "Syncing version from __version__.py to spec file..."
    python3 "$PROJECT_ROOT/.github/scripts/sync_version.py"
}

show_version() {
    cd "$PROJECT_ROOT"
    VERSION=$(python3 -c "import sys; sys.path.insert(0, '.'); from aws_connect.__version__ import __version__; print(__version__)")
    SPEC_VERSION=$(grep '^Version:' aws-connect.spec | awk '{print $2}')

    echo "Python __version__.py: $VERSION"
    echo "Spec file version:     $SPEC_VERSION"

    if [ "$VERSION" = "$SPEC_VERSION" ]; then
        echo "✓ Versions match"
    else
        echo "✗ Versions do not match! Run: $0 sync-version"
        exit 1
    fi
}

build_local() {
    echo "Building RPM for local system..."
    cd "$PROJECT_ROOT"

    # Sync version first
    sync_version

    # Setup RPM build tree
    rpmdev-setuptree

    VERSION=$(grep '^Version:' aws-connect.spec | awk '{print $2}')

    # Create source tarball
    tar --exclude='.git' \
        --exclude='*.rpm' \
        --exclude='rpmbuild' \
        --transform "s,^,aws-connect-${VERSION}/," \
        -czf ~/rpmbuild/SOURCES/aws-connect-${VERSION}.tar.gz .

    # Build RPM
    rpmbuild -ba aws-connect.spec

    echo ""
    echo "✓ Build complete! RPMs created:"
    find ~/rpmbuild/RPMS ~/rpmbuild/SRPMS -name "*.rpm" -type f
}

build_all() {
    echo "Building RPMs for Fedora 44, 45, and Rawhide using containers..."
    cd "$PROJECT_ROOT"

    # Sync version first
    sync_version

    for FEDORA_VERSION in 44 45 rawhide; do
        echo ""
        echo "================================"
        echo "Building for Fedora ${FEDORA_VERSION}..."
        echo "================================"

        podman run --rm -v "$PROJECT_ROOT:/workspace:Z" \
            docker.io/library/fedora:${FEDORA_VERSION} \
            /bin/bash -c "
                set -euo pipefail
                cd /workspace
                dnf install -y rpm-build rpmdevtools python3-devel python3-setuptools python3-pip
                dnf install -y python3-wheel python3-build pyproject-rpm-macros
                dnf install -y python3-pytest python3-pyqt6 python3-boto3 python3-botocore
                rpmdev-setuptree
                VERSION=\$(grep '^Version:' aws-connect.spec | awk '{print \$2}')
                tar --exclude='.git' --exclude='*.rpm' --exclude='rpmbuild' \
                    --transform \"s,^,aws-connect-\${VERSION}/,\" \
                    -czf ~/rpmbuild/SOURCES/aws-connect-\${VERSION}.tar.gz .
                rpmbuild -ba aws-connect.spec
                mkdir -p /workspace/rpmbuild/fedora${FEDORA_VERSION}
                cp ~/rpmbuild/RPMS/noarch/*.rpm /workspace/rpmbuild/fedora${FEDORA_VERSION}/
                cp ~/rpmbuild/SRPMS/*.rpm /workspace/rpmbuild/fedora${FEDORA_VERSION}/
            "
    done

    echo ""
    echo "✓ All builds complete! RPMs created in rpmbuild/ directory:"
    find "$PROJECT_ROOT/rpmbuild" -name "*.rpm" -type f
}

clean() {
    echo "Cleaning build artifacts..."
    rm -rf ~/rpmbuild
    rm -rf "$PROJECT_ROOT/rpmbuild"
    find "$PROJECT_ROOT" -name "*.rpm" -delete
    find "$PROJECT_ROOT" -name "*.tar.gz" -delete
    echo "✓ Clean complete"
}

# Main command handling
case "${1:-help}" in
    sync-version)
        sync_version
        ;;
    build-local)
        build_local
        ;;
    build-all)
        build_all
        ;;
    clean)
        clean
        ;;
    version)
        show_version
        ;;
    help|--help|-h)
        show_help
        ;;
    *)
        echo "Unknown command: $1"
        echo ""
        show_help
        exit 1
        ;;
esac
