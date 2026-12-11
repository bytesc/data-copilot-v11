from utils.context_trim import call_with_context_retry, cap_text
from utils.get_config import config_data
from .tools_def import explain_data, exe_sql, load_data, \
    get_save_image_path, search_web, fetch_webpage, exe_mcp
from .custom_tools_def import get_onemap_minimap, get_onemap_static_map, predict_hdb_price, get_osm_minimap, get_osm_static_map, get_streetdirectory_minimap, get_streetdirectory_static_map, search_streetdirectory, search_osm

FUNCTION_DICT = {
    "explain_data": explain_data,
    "exe_sql": exe_sql,
    "load_data": load_data,
    "get_save_image_path": get_save_image_path,
    # "get_onemap_minimap": get_onemap_minimap,
    "get_onemap_static_map": get_onemap_static_map,
    "get_osm_minimap": get_osm_minimap,
    "get_streetdirectory_minimap": get_streetdirectory_minimap,
    "get_streetdirectory_static_map": get_streetdirectory_static_map,
    "search_streetdirectory": search_streetdirectory,
    # "search_osm": search_osm,
    # "get_osm_static_map": get_osm_static_map,
    "predict_hdb_price": predict_hdb_price,
    # "search_web": search_web,
    # "fetch_webpage": fetch_webpage,
}

# `exe_mcp` is only exposed to generated code while MCP is enabled. The Action
# phase already blocks `explore_mcp`/`exe_mcp` when `enable_mcp` is false, so
# omitting it from this catalogue keeps the code-gen function list, the
# explore_functions catalogue and the sandbox whitelist (which reads
# FUNCTION_DICT) in sync, instead of promising a capability the deployment
# disabled.
if config_data.get("enable_mcp", True):
    FUNCTION_DICT["exe_mcp"] = exe_mcp

FUNCTION_IMPORT = {
    explain_data: "from agent.tools.tools_def import explain_data",
    exe_sql: "from agent.tools.tools_def import exe_sql",
    load_data: "from agent.tools.tools_def import load_data",
    get_save_image_path: "from agent.tools.tools_def import get_save_image_path",
    search_web: "from agent.tools.tools_def import search_web",
    fetch_webpage: "from agent.tools.tools_def import fetch_webpage",
    exe_mcp: "from agent.tools.tools_def import exe_mcp",
    # get_onemap_minimap: "from agent.tools.custom_tools_def import get_onemap_minimap",
    get_onemap_static_map: "from agent.tools.custom_tools_def import get_onemap_static_map",
    get_osm_minimap: "from agent.tools.custom_tools_def import get_osm_minimap",
    get_streetdirectory_minimap: "from agent.tools.custom_tools_def import get_streetdirectory_minimap",
    get_streetdirectory_static_map: "from agent.tools.custom_tools_def import get_streetdirectory_static_map",
    search_streetdirectory: "from agent.tools.custom_tools_def import search_streetdirectory",
    # search_osm: "from agent.tools.custom_tools_def import search_osm",
    # get_osm_static_map: "from agent.tools.custom_tools_def import get_osm_static_map",
    predict_hdb_price: "from agent.tools.custom_tools_def import predict_hdb_price",
}

ASSIST_FUNCTION_DICT = {
    # exe_sql: [explain_data],
    get_streetdirectory_minimap: [search_streetdirectory],
    get_streetdirectory_static_map: [search_streetdirectory],
}

CUSTOM_FUNC_NAMES = {name for name, func in FUNCTION_DICT.items()
                     if getattr(func, '__module__', '').endswith('.custom_tools_def')}

IMPORTANT_FUNC = [
    "load_data", "get_save_image_path"
]

FUNCTION_DESCRIPTION = {
    key: '\n'.join(func.__doc__.splitlines()[1:4]) for key, func in FUNCTION_DICT.items()
}


def get_function_prompt(question, level=0):
    pre_prompt = """ 
Please select ALL functions that will be called in the generated code to solve the problem.
Include every function from the list below that will appear in the code, including utility functions.

CRITICAL: When the plan involves querying or analyzing data from the database, you MUST select exe_sql. 
Only use search_web or fetch_webpage when the plan explicitly requires external web data. 
Database queries take priority over web search when both are available.
"""
    function_prompt = """ 
Here is the functions you can use:
"""
    example_code = """
Please only return the names list of the functions split by ","
Do not add any explanations of commands!!!
Return an empty response if you think all functions are needed.
Return "solved" if no functions are needed.

Example 1:
exe_sql, get_save_image_path

Example 2:
exe_sql
"""
    return pre_prompt + function_prompt + cap_text(str(FUNCTION_DESCRIPTION), level) + example_code + "question:" + cap_text(question, level)


def get_function_info(question, llm, use_all_functions=False, brief=False):
    if use_all_functions:
        function_set = set(FUNCTION_DICT.values())
        for main_function in FUNCTION_DICT.values():
            assist_functions = ASSIST_FUNCTION_DICT.get(main_function)
            if assist_functions:
                for assist_function in assist_functions:
                    function_set.add(assist_function)
        function_info = ""
        function_import = []
        for function in function_set:
            if brief:
                function_info += "\n" + '\n'.join(str(function.__doc__).splitlines()[:3]) + "\n"
            else:
                function_info += "\n" + str(function.__doc__) + "\n"
            import_list = FUNCTION_IMPORT.get(function)
            if import_list:
                function_import.append(import_list)

        return function_set, function_info, function_import

    function_list_str = call_with_context_retry(lambda lvl: get_function_prompt(question, level=lvl), llm).content
    if function_list_str == "solved":        return {}, "solved", []
    function_list = [part.strip() for part in function_list_str.split(',')]
    function_list = [f for f in function_list if f]
    if not function_list:
        return get_function_info(question, llm, use_all_functions=True, brief=brief)
    for f in IMPORTANT_FUNC:
        if f not in function_list:
            function_list.append(f)
    function_set = set()
    for function_name in function_list:
        function = FUNCTION_DICT.get(function_name)
        if function:
            function_set.add(function)
            assist_functions = ASSIST_FUNCTION_DICT.get(function)
            if assist_functions:
                for assist_function in assist_functions:
                    function_set.add(assist_function)
    function_info = ""
    function_import = []
    for function in function_set:
        if brief:
            function_info += "\n" + '\n'.join(str(function.__doc__).splitlines()[:3]) + "\n"
        else:
            function_info += "\n" + str(function.__doc__) + "\n"
        import_list = FUNCTION_IMPORT.get(function)
        if import_list:
            function_import.append(import_list)
    return function_set, function_info, function_import
