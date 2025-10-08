from airflow import XComArg
from airflow.decorators import dag, task
from datetime import datetime
import os, sys
import pandas as pd
from typing import cast

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from plugins.utmb_pipeline import (
    utmb_extract_page,
    utmb_extract_data,
    utmb_extract_clean_data,
    utmb_transform_data,
    load_data_to_db, 
    get_race_details,
    transform_race_details
)


@dag(
    start_date=datetime(2025, 1, 15),
    schedule=None,
    catchup=False,
    default_args={"owner": "Thibaut Donis"},
)
def utmb_flow():
    @task  # extract from utmb using selenium and beautifulsoup
    def utmb_extract() -> list:
        data_complete = []
        for p in range(1, 4):  # there are 3 pages with races
            page = utmb_extract_page(
                f"https://www.finishers.com/en/courses?page={p}&series=utmbevent"
            )
            data = utmb_extract_data(page)
            data = utmb_extract_clean_data(data)
            data_complete.extend(data)
        return data_complete
    
    @task # get races details
    def races_extract(data:list)->list:
        races_details =[]
        for race in data:
            url = race.get("link")
            name = race.get("name")
            page = utmb_extract_page(url)
            details = get_race_details(page,name)
            races_details.extend(details) 
        return races_details

    @task()  # transform data
    def utmb_transform(data: list) -> pd.DataFrame:
        data_transformed = utmb_transform_data(data)
        df = pd.DataFrame(data_transformed)
        return df
    
    @task # clean race details
    def races_cleaned(data:list)->pd.DataFrame:
        races_details_clean = transform_race_details(data)
        return races_details_clean
    
    @task #merge the two datasets 
    def merge_data(df1:pd.DataFrame, df2:pd.DataFrame)->pd.DataFrame:
        data_final = pd.merge(df1,df2,on=['name','distance'])
        return data_final

    @task()  # load data to duckdb
    def utmb_load(data_cleaned: pd.DataFrame):

        load_data_to_db(data_cleaned)

    raw_data: XComArg = utmb_extract()
    transformed_data: XComArg = utmb_transform(cast(list, raw_data))
    raw_races: XComArg = races_extract(cast(list,raw_data))
    cleaned_races:XComArg = races_cleaned(cast(list,raw_races))
    final_data:XComArg = merge_data(cast(pd.DataFrame,transformed_data),cast(pd.DataFrame,cleaned_races))
    utmb_load(cast(pd.DataFrame, final_data))


utmb_flow()
