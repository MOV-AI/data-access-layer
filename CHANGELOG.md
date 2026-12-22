# Changelog

## v3.34.9
- [BP-1992](https://movai.atlassian.net/browse/BP-1992): Fix slow Fleetboard caused by statistics requests
  - Run callbacks in a separate worker thread to prevent blocking

## v3.34.8
- [BP-1979](https://movai.atlassian.net/browse/BP-1979): Users can change documents without the scope permission
  - Importer and Exporter check user permissions for each document before performing any operation on it.
  - Importer and Exporter refuse document names with `*`, `?`, `[` or `\` (an import of `Scope:x*` deleted the documents matching `x*`).

## v3.34.7
- [BP-1989](https://movai.atlassian.net/browse/BP-1989): Flow validation fails to understand configuration parsing
  - Fix flow parameters in the flow itself raising an error -- they follow the same parsing path as other flow parameters.
  - Fix circular dependency of parameters not raising validator error.
  - Fix falsey parsed values being overwritten by defaults.
  - Fix stale configuration values being used by the parser
    - Configuration errors now specify which key(s) caused the issue and why (missing, not a valid value, ...)

## v3.34.6
- [BP-1988](https://movai.atlassian.net/browse/BP-1988): Node linked to start in both a flow and its subflow is launched twice and one process is never terminated
  - Return each start node of a Flow once, also when it is linked to start by both the flow and its subflow

## v3.34.5
- [DP-2313](https://movai.atlassian.net/browse/DP-2313): security: revoke GitHub personal access tokens leaked in data-access-layer, movai-flow and published PyPI packages
  - Delete dal/classes/authentication.py and its .gitignore entry

## v3.34.4
- [BP-1960](https://movai.atlassian.net/browse/BP-1960): Add timezone offset to alert timestamps.

## v3.34.3
- [BP-1976](https://movai.atlassian.net/browse/BP-1976): Failing to export all metadata in Studio pipeline
  - Export a Package only as its files, without a metadata JSON that fails on binary file contents
  - Write binary files in binary mode on export
  - Test the export of a Package with a binary file (map PNG)

## v3.34.2
- [BP-1954](https://movai.atlassian.net/browse/BP-1954): Add unit tests for Packages class
  - Test the Redis keys and values Package writes for a 150 MB file, saved the way Robotics saves maps and point clouds

## v3.34.1
- [BP-1829](https://movai.atlassian.net/browse/BP-1829): Refactor tools/backup.py
  - Raise exception when file to import is not found

## v3.34.0
- [BP-1842](https://movai.atlassian.net/browse/BP-1842): Optimize flow validation.
  - Memoize flow resolution for each context.
  - Serialize only necessary parameters from a template.
  - Optimize Redis access by avoiding full SCAN operations.
  - Add active invalidation of ScopesTree cache (DocumentChangeTracker).

## v3.33.0
- [BP-1829](https://movai.atlassian.net/browse/BP-1829): Refactor tools/backup.py
  - Moved scope specific code to corresponding scopes
  - Created missing scopes
  - Moved ProjectSource to it's own file
  - Factored main import/export logic
  - Updated tests

## v3.32.5
- [BP-1882](https://movai.atlassian.net/browse/BP-1882): Remove dead code from migration from InfluxDB to Mimir/Loki

## v3.32.4
- [BP-1870](https://movai.atlassian.net/browse/BP-1870): Metadata export endpoint -- allow for exporter to report failures and continue.

## v3.32.3
- [BP-1705](https://movai.atlassian.net/browse/BP-1705): Metadata import endpoint -- allow for importer to report failures and continue.

## v3.32.2
- [BP-1794](https://movai.atlassian.net/browse/BP-1794): Start Node can be broken by creating a node called start
  - Revert node's port name validation

## v3.32.1
- [BP-1785](https://movai.atlassian.net/browse/BP-1785): Add more detailed error message for undefined parameter references in flows

## v3.32.0
- [BP-1798](https://movai.atlassian.net/browse/BP-1798): Package installation failed silently during project-hik pipeline.
- [BP-1828](https://movai.atlassian.net/browse/BP-1828): Add featureflag to scope validations

## v3.31.2
- [BP-1795](https://movai.atlassian.net/browse/BP-1795): Send alert deactivation data to Loki.
- [BP-1734](https://movai.atlassian.net/browse/BP-1734): Expose new metrics API to callbacks.

## v3.31.1
- [BP-1794](https://movai.atlassian.net/browse/BP-1794): Start Node can be broken by creating a node called start

## v3.31.0
- [BP-1785](https://movai.atlassian.net/browse/BP-1785): Project and Flow validations carry recursive context for parameter parsing validations.

## v3.30.2
- [BP-1785](https://movai.atlassian.net/browse/BP-1785): Links should allow connection of combinations of ROS1/ROS2 Publisher/Subscriber.
  - Static parsing should not declare an undefined var parameter reference as an error as these can be created and altered at runtime.

## v3.30.1
- [BP-1774](https://movai.atlassian.net/browse/BP-1774): Cleanup logs for parser errors with a traceback for clearer understanding of nested reference failures.
- [BP-1785](https://movai.atlassian.net/browse/BP-1785): Flow validation also checks all subflows for validation issues, and returns a comprehensive list of all issues found in the flow and its subflows.

## v3.30.0
- [BP-1800](https://movai.atlassian.net/browse/BP-1800): Add usage search support for Callbacks

## v3.29.0
- Branch out for EE 3.0.1

## v3.28.2
- [BP-1680](https://movai.atlassian.net/browse/BP-1680): Fix eval_flow to allow for subflow to extract flow params from direct parent

## v3.28.1
- Always format json files

## v3.28.0
- [BP-1792](https://movai.atlassian.net/browse/BP-1792): Add document name and type to validator response issues

## v3.27.1
- [BP-1797](https://movai.atlassian.net/browse/BP-1797): Fix update_portdata overwriting old messages in Redis

## v3.27.0
- [BP-1680](https://movai.atlassian.net/browse/BP-1680): Fix cascading propagation of flow parameters during parsing
  - Add referenced parameter validation to ProjectValidator
  - Add FlowValidator to perform validations at individual flow level
  - Add tests for FlowValidator, new validation logic in ProjectValidator and flow parameter propagation during parsing

## v3.26.1
- [BP-1731](https://movai.atlassian.net/browse/BP-1731): [Workspace-agent | ros1] Implement ros1 init local db in workspace agent
  - Remove old init_local_db

## v3.26.0
- [BP-1747](https://movai.atlassian.net/browse/BP-1747): Project Validator translated to Redis from mobtest/proj_tests
  - Add tests for project validator

## v3.25.6
- [BP-1719](https://movai.atlassian.net/browse/BP-1719): Allow for both in-memory and file-system project sources for metadata import.

## v3.25.5
- [BP-1714](https://movai.atlassian.net/browse/BP-1714): Validate file size and safeguard for noneviction raised errors
  - Add validation for file size is lower than available memory before writing to Redis.

## v3.25.4
- [BP-1715](https://movai.atlassian.net/browse/BP-1715): Add tests for scopes import/export functionality

## v3.25.3
- [BP-1704](https://movai.atlassian.net/browse/BP-1704): Optimize and remove unused imports
  - Use lazy imports for dal/scopes
  - Remove unused code from dal.scopes.callback

## v3.25.2
- [BP-899](https://movai.atlassian.net/browse/BP-899): Not possible to obtain active_flow
  - Use Redis pipeline when writing

## v3.25.1
- [BP-1703](https://movai.atlassian.net/browse/BP-1703): Apply DEVICE_NAME to robot name on init, rather than a temporary name

## v3.25.0
- [BP-1673](https://movai.atlassian.net/browse/BP-1673): List mandatory ports based on Node type

## v3.24.6
- [BP-1685](https://movai.atlassian.net/browse/BP-1685): Fix spam on lock release when in standalone

## v3.24.5
- [BP-1636](https://movai.atlassian.net/browse/BP-1636): ROS2 - Init local DB

## v3.24.4
- [BP-1687](https://movai.atlassian.net/browse/BP-1687): The Robot().Status["active_flow"] is not set

## v3.24.3
- [BP-1685](https://movai.atlassian.net/browse/BP-1685): DELETE lock is giving 200 when response is success:false

## v3.24.2
- [BP-1684](https://movai.atlassian.net/browse/BP-1684): On system load, getting a db client might timeout. Can stop the flow!

## v3.24.2
- [BP-1675](https://movai.atlassian.net/browse/BP-1621): The Robot().Status["active_scene"] is not set

## v3.24.1
- [BP-1683](https://movai.atlassian.net/browse/BP-1683): We should not be able to create a State Node with only MovAI/Init and MovAI/Exit

## v3.24.0
- [BP-1651](https://movai.atlassian.net/browse/BP-1651): ROS2 - Enable ROS2 Node and Launch template creation

## v3.23.0
- [BP-1621](https://movai.atlassian.net/browse/BP-1621): Setup comms handler on detached spawner side
  - Move init_local_db from flow_initiator to dal

## v3.22.1
- [BP-1626](https://movai.atlassian.net/browse/BP-1626): Bleach missing for manager flow

## v3.22.0
- [BP-1585](https://movai.atlassian.net/browse/BP-1585): Set field value and some SharedDataEntry instantiations are taking too long
  - Split redis and json schemas
  - Delete GraphicAsset
  - Move API (now DBSchema) class out of MovaiDB
  - Improve scope instantiation by caching relevant class attributes
  - Use movaidb scope attribute where possible
  - Delete 2.0 unused schemas

## v3.21.0
- [BP-1554](https://movai.atlassian.net/browse/BP-1554): Create an API to get latest changes by user based on time

## v3.20.3
- [BP-1581](https://movai.atlassian.net/browse/BP-1581): Robot Parameter['started'] does not exist until the start button is pressed on Fleetboard
- Fix with_db tests flakiness
- Add changelog to sphinx documentation

## v3.20.2
- [BP-1552](https://movai.atlassian.net/browse/BP-1552) Fix extra argument in legacy parser.
  - Add tests for mobdata import/export/remove.

## v3.20.1
- [BP-1584](https://movai.atlassian.net/browse/BP-1584): Make usage search types BaseModels

## v3.20.0
- [BP-1552](https://movai.atlassian.net/browse/BP-1552) Search for node and subflow usage in robot
  - Add mobdata search commands to search for Node and Flow usage

## v3.19.1
- [BP-1586](https://movai.atlassian.net/browse/BP-1586): DockState node stops working

## v3.19.0
- Add `FleetRobot.id_to_name`
## v3.18.0
- [BP-1555](https://movai.atlassian.net/browse/BP-1555): MovaiDB now handles auxiliary logic for patterns and keys previously in backend/wsredissub

## v3.17.0
- [BP-1418](https://movai.atlassian.net/browse/BP-1418): Update GraphicScene PUT/POST to fullfil FE requirements

## v3.16.2
- [BP-1420](https://movai.atlassian.net/browse/BP-1420): Skip removal of Package:maps and Package:point_clouds on import

## v3.16.1
- [BP-1548](https://movai.atlassian.net/browse/BP-1548): Await check_permissions
  - InternalUser has permission to CREATE, READ, UPDATE, and RESET itself (but not DELETE or EXECUTE)
  -  Move extra callback execution permission check to Callback Scope
  - Add user permission tests.

## v3.16.0
- [BP-1471](https://movai.atlassian.net/browse/BP-1471): Create API to remove robot (Migrate old remove robot API)
  - Change FleetRobot.remove_entry vague exceptions to more specific ones

## v3.15.0
- [BP-1545](https://movai.atlassian.net/browse/BP-1545): Remove old Alerts implementation

## v3.14.0
- [BP-1460](https://movai.atlassian.net/browse/BP-1460): API to expose fleet information

## v3.13.0
- [BP-1539](https://movai.atlassian.net/browse/BP-1539): API for alert status and to get list of active alerts

## v3.12.2
- [BP-1115](https://movai.atlassian.net/browse/BP-1115): Losen aiohttp dep due to fixes in aiohttp==3.8.4
  - From [aiohttp==3.8.4](https://docs.aiohttp.org/en/latest/changes.html#id278):
    - Fixed ConnectionResetError not being raised after client disconnection in SSL environments.
      - This has impact server side, where the handler would remain running

## v3.12.1
- [BP-1531](https://movai.atlassian.net/browse/BP-1531): Failing to update alerts templates

## v3.12.0
- [BP-1530](https://movai.atlassian.net/browse/BP-1530): Add validation for alert placeholder arguments
  - Add tests

## v3.11.0
- [BP-1518](https://movai.atlassian.net/browse/BP-1518): Create alerts history API
  - Use pydantic classes
  - Add FleetRobot.name_to_id

## v3.10.1
- [BP-1519](https://movai.atlassian.net/browse/BP-1519): Edit Alert schema

## v3.10.0
- [BP-1521](https://movai.atlassian.net/browse/BP-1521): Logic to activate and deactivate alert
- [BP-1520](https://movai.atlassian.net/browse/BP-1520): Deactivate alerts on start / stop flow

## v3.9.1
- [BP-1488](https://movai.atlassian.net/browse/BP-1488): Translation PO file name separator is valid for metadata name

## v3.9.0
- [BP-1462](https://movai.atlassian.net/browse/BP-1462): Translation implementation
  - Add tool to collect logs to be translated

## v3.8.0
- [BP-1462](https://movai.atlassian.net/browse/BP-1462): Translation implementation
  - Singleton - lock only on first instantiation
  - Add `subscribe_by_args_decoded` to simplify subscription

## v3.7.1
- [BP-1470](https://movai.atlassian.net/browse/BP-1470): Move DEFAULT_LANGUAGE to central location

## v3.7.0
- [BP-1456](https://movai.atlassian.net/browse/BP-1456): Add support for user language configuration
  - Introduced `language` attribute for `BaseUser` and `InternalUser` models.
  - Added validation for `language` using `VALID_LANGUAGES` from `movai_core_shared.consts`.
  - Updated JSON schemas (`InternalUser.json` and `User.json`) to include the `Language` field.
  - Added getter and setter for the `language` property in `BaseUser`.

## v3.6.0
- [BP-1472](https://movai.atlassian.net/browse/BP-1472): Import / remove / remove Translation scope

## v3.5.1
- [BP-1476](https://movai.atlassian.net/browse/BP-1476): tools.backup root-path (-r) parameter is not working

## v3.5.0
- [BP-1463](https://movai.atlassian.net/browse/BP-1463): Create translation scope

## v3.4.1
- Fix mobdata usage (missing 1 required positional argument: 'args')

## v3.4.0
- Add pylint, remove deadcode (dalapi, protocols, packagefile)
- Remove Git classes

## v3.3.1
- Fix version number, the version still includes [BP-1441](https://movai.atlassian.net/browse/BP-1441): Operator does not have permission to get scene

## v3.2.10
- **Disregard version, the version number went from 3.3.0 to 3.2.10 by mistake**
- [BP-1441](https://movai.atlassian.net/browse/BP-1441): Operator does not have permission to get scene

## v3.3.0
- [DP-1843](https://movai.atlassian.net/browse/DP-1843): Create mobdata

## v3.2.9
- [BP-1429](https://movai.atlassian.net/browse/BP-1429): Enable tests using docker compose in dal

## v3.2.8
- [BP-1390](https://movai.atlassian.net/browse/BP-1434): Caching of flow's node dependencies.

## v3.2.7
- [BP-1434](https://movai.atlassian.net/browse/BP-1434): Duplicated logs on spawner

## v3.2.6
- [BP-1420](https://movai.atlassian.net/browse/BP-1420): Initial cleanup on backup tool

## v3.2.5
- [BP-1311](https://movai.atlassian.net/browse/BP-1311): Backend taking long to delete document / error in response

## v3.2.4
- Add tests using docker compose
- Only get TTL if already in attributes
- Allow setting TTL using add("Parameter", ...) syntax

## v3.2.3
- [BP-1365](https://movai.atlassian.net/browse/BP-1365): Fix call to get_param

## v3.2.2
- [BP-1328](https://movai.atlassian.net/browse/BP-1328): Improve TTL on Robot parameters

## v3.2.1
- [BP-1303](https://movai.atlassian.net/browse/BP-1303): Rosparam.get_param() of a disabled parameter returns the value instead of None

## v3.1.2
- [BP-1405](https://movai.atlassian.net/browse/BP-1405): Backeng logs an error if someone tries to login with a user that does not exist

## v3.1.1
- [BP-1399](https://movai.atlassian.net/browse/BP-1399): Format code

## v3.1.0
- [BP-1312](https://movai.atlassian.net/browse/BP-1312): Validation of ability for non-super user to run callbacks is broken

## v3.0.5
- Revert BP-1310
- [RP-3269](https://movai.atlassian.net/browse/RP-3269): Have HFM working on the real lab (v3.0.5.3)
  - Add robot type and robot model to robot class

## v3.0.4
- [BP-1371](https://movai.atlassian.net/browse/BP-1371): NameError: name 'gd' is not defined

## v3.0.3
- [BP-1360](https://movai.atlassian.net/browse/BP-1360): Metrics no longer available when running cloud function

## v3.0.2
- [BP-1339](https://movai.atlassian.net/browse/BP-1339): Migrate data-access-layer to py-workflow@v2
- [BP-1342](https://movai.atlassian.net/browse/BP-1342): Move the middleware and GD_Callback from gd-node (v3.0.2.3)
- Review Node set_type (v3.0.2.4)
- [BP-1310](https://movai.atlassian.net/browse/BP-1310): Cache configurations and flow dependencies (v3.0.2.5)
- [BP-1330](https://movai.atlassian.net/browse/BP-1330): Implement Async Callbacks (v3.0.2.6)
- [BP-1330](https://movai.atlassian.net/browse/BP-1330): Send commands to Robot async (v3.0.2.7)
- [BP-1310](https://movai.atlassian.net/browse/BP-1310): Enable fetching yamls directly from db instead of cached (v3.0.2.8)
- [BP-1328](https://movai.atlassian.net/browse/BP-1328): Add TTL to robot parameters (v3.0.2.9)

## v3.0.1
- [BP-1322](https://movai.atlassian.net/browse/BP-1322): Move WSRedisSub and Var_Subscriber

## v3.0.0 (same as v2.5.0.35)
- [BP-1319](https://movai.atlassian.net/browse/BP-1319): Move development to main branch
- Merge `releases/2.5.0` into `main` to bring history
