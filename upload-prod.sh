#!/bin/sh
echo "Uploading...."

python3 -m twine upload dist/rointe_sdk-1.6.1.tar.gz -r pypi --verbose
