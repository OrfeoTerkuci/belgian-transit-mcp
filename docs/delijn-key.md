# De Lijn API key

`find_stop`, `next_departures`, `stop_diversions` and `plan_commute` need a free key for De Lijn. The train
tools, the STIB/MIVB part of the first three, and `plan_commute` with only a train work without it.

## Storing the key

1. Register at <https://data.delijn.be> and subscribe to the product **Open Data Free**.
2. Store the key:

   ```powershell
   uvx --from git+https://github.com/OrfeoTerkuci/belgian-transit-mcp belgian-transit-mcp setup
   ```

   This asks for the key with hidden input, tests it with one De Lijn request, and saves it only if
   that works. The key goes into the credential store of your operating system: Windows Credential
   Manager, macOS Keychain or the Linux Secret Service.
3. Restart your MCP client. The server reads the key when it starts. If you use Claude Desktop, mind
   that quitting it also stops the sessions that are running in it.

`setup --show` says whether a key is set and where it comes from, without showing it.
`setup --reset` removes the stored key. `check` tests the key with a live request, or says that De
Lijn isn't configured.

## What the credential store protects against

The credential store keeps the key out of plain text config files. It doesn't hide the key from
other programs: anything that runs under your user account can still read it.

## Using an environment variable instead

Set `DELIJN_API_KEY` in the MCP server's environment, for example on a machine without a credential store. If both are set, the
stored key is used and the variable is ignored. After `setup --reset`, the variable applies again.

## Limits

De Lijn limits the use of its open data, but doesn't publish the numbers. The server sends at most 2
requests per second.
