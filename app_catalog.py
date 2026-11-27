"""Read installed app identifiers directly from the selected device."""
import argparse
import asyncio
import json


async def catalog(udid):
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.installation_proxy import InstallationProxyService
    async with await create_using_usbmux(serial=udid) as device:
        async with InstallationProxyService(device) as service:
            apps = await service.browse(attributes=["CFBundleDisplayName", "CFBundleName", "CFBundleIdentifier", "CFBundleExecutable", "ApplicationType", "Path"])
    return sorted([{"name": app.get("CFBundleDisplayName") or app.get("CFBundleName") or app.get("CFBundleExecutable") or app.get("CFBundleIdentifier"),
                    "executable": app.get("CFBundleExecutable", ""), "bundle_id": app.get("CFBundleIdentifier", ""),
                    "type": app.get("ApplicationType", ""), "path": app.get("Path", "")}
                   for app in apps], key=lambda app: str(app["name"]).casefold())


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--udid", required=True)
    print(json.dumps(asyncio.run(catalog(parser.parse_args().udid)), ensure_ascii=False))
