from setuptools import setup, find_packages

setup(
    name="frappe_r2_storage",
    version="0.1.0",
    description="Cloudflare R2 storage backend for Frappe / ERPNext",
    author="Your Company",
    author_email="admin@yourcompany.com",
    packages=find_packages(),
    zip_safe=False,
    include_package_data=True,
    install_requires=[
        "boto3>=1.28.0",
    ],
)
