"""Read the deployed wheel metadata without importing or querying packages."""
import hashlib
import json
from importlib import metadata
from pathlib import PurePosixPath


def inventory():
    packages = []
    for distribution in metadata.distributions():
        package = distribution.metadata
        notices = {}
        for entry in distribution.files or ():
            path = PurePosixPath(entry)
            if not any(part.endswith(".dist-info") for part in path.parts):
                continue
            if "licenses" not in path.parts and not path.name.lower().startswith(("license", "notice", "copying")):
                continue
            file = distribution.locate_file(entry)
            if file.is_file():
                notices[entry.as_posix()] = hashlib.sha256(file.read_bytes()).hexdigest()
        classifier = [value for value in package.get_all("Classifier", []) if value.startswith("License ::")]
        packages.append({
            "name": package["Name"], "version": distribution.version,
            "license_expression": package.get("License-Expression"),
            "license_classifiers": classifier,
            "notice_sha256": notices,
        })
    return sorted(packages, key=lambda package: package["name"].lower())


if __name__ == "__main__":
    print(json.dumps(inventory(), sort_keys=True))
