from pyparsing import html_comment
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException
import pandas as pd
import numpy as np
from bs4 import BeautifulSoup
from emoji import replace_emoji
import re, os, sys, time, bs4
import duckdb
from langchain_huggingface import HuggingFaceEmbeddings
from sympy import Q

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from plugins.utils import round_to_nearest_5, get_lat_long, clean_dates, get_offered_X


def utmb_extract_page(url: str, local: bool = False) -> str:
    print("Extracting data from...", url)
    options = webdriver.ChromeOptions()
    remote_webdriver = "remote_chromedriver"
    options.add_argument("--no-sandbox")
    options.add_argument("-headless")
    options.page_load_strategy = "normal"
    if local:
        driver = webdriver.Chrome(options=options)
    else:
        driver = webdriver.Remote(f"{remote_webdriver}:4444/wd/hub", options=options)
    driver.get(url)

    # Wait for dynamic content to load
    print("Waiting for page to load...")
    start_time = time.time()
    # this will trigger the error everytime but the page will load correctly and the correct data will be extracted (yey)
    try:
        element = WebDriverWait(driver, 2).until(
            EC.presence_of_element_located(
                (By.CLASS_NAME, "style_EventPreview__kWm7L group no-link-underline")
            )
        )
    except TimeoutException as e:
        print("Loaded!")

    # Wait for dynamic content to load
    page_source = driver.page_source
    driver.quit()
    end_time = time.time()
    print(f"Page loaded in {end_time-start_time} seconds")
    return page_source


def utmb_extract_data(html: str) -> bs4.element.ResultSet:
    soup = BeautifulSoup(html, "html.parser")
    events: bs4.element.ResultSet = soup.find_all(
        "a", {"class": "style_EventPreview__kWm7L group no-link-underline"}
    )
    print(f"Found {len(events)} events")
    return events


def utmb_extract_clean_data(data: bs4.element.ResultSet) -> list:
    data_cleaned: list = []
    for i in range(0, len(data)):

        row = data[i]
        values: dict = {
            "name": row.find("div", {"class": "typo-h4 leading-tight mb-1"}).text,
            "distance": row.find("div", {"class": "styles_Distances__GLSe1"}).text,
            "date": row.find(
                "div", {"class": "flex flex-row items-center style_Date__UbJPv py-1"}
            ).text,
            "date_confirmed": (
                True
                if row.find(
                    "span", {"class": "styles_Chip__5DJ6w styles_Confirmed__talWF"}
                )
                else False
            ),
            "country": row.find("div", {"class": "style_City__mrIOD"})
            .find("img")
            .get("title"),
            "city": row.find("div", {"class": "style_City__mrIOD"}).text,
            "styles": row.find(
                "div", {"class": "style_Tags__1wVj6 nice-scrollbar"}
            ).text,
            "discipline": row.find("div", {"class": "style_Disciplines__KoinH"}).text,
            "image": row.find("img").get("src") if row.find("img") else "NO IMAGE",
            "link": "https://www.finishers.com" + row.get("href"),
        }
        data_cleaned.append(values)
    return data_cleaned


def utmb_transform_data(d: list | pd.DataFrame) -> pd.DataFrame:
    data: pd.DataFrame = pd.DataFrame(d)
    # remove  "by UTMB®" in name
    data.loc[:, "name"] = data["name"].str.replace("by UTMB®", "")
    data.loc[:, "name"] = data["name"].str.replace("by UTMB ®", "")
    data.loc[:, "name"] = data["name"].str.strip()

    # in distances remove "km" and split by " " and create a row per event and distance
    data["distance"] = (
        data["distance"].str.replace("km", "").str.strip().str.split("\xa0")
    )
    data = data.explode(["distance"]).reset_index(drop=True)
    data['distance'] = data['distance'].astype(float)

    # in date remove "Date confirmed" and split by into year, month, day and duration (days)
    data["date"] = data["date"].str.replace("Date confirmed", "").str.strip()
    ## To finish

    # in styles remove emojis, +X and create dummies split by emoji (?)
    data["styles"] = data["styles"].apply(lambda d: re.sub(r"\+\d+", "", d)).str.strip()
    data["styles"] = data["styles"].str.replace("®", "")
    data["styles"] = (
        data["styles"]
        .apply(lambda d: replace_emoji(d, replace="\xa0"))
        .str.replace(" ", "")
        .str.strip()
        .str.split("\xa0")
    )
    styles_unique: np.ndarray = data["styles"].explode().unique()
    for style in sorted(styles_unique):
        data["style_" + str(style)] = data["styles"].apply(lambda x: style in x)

    # in discipline create dummies split on +X
    data["discipline"] = (
        data["discipline"]
        .apply(lambda d: re.sub(r"\+\d+", "\xa0", d))
        .str.strip()
        .str.split("\xa0")
    )
    discipline_unique: np.ndarray = data["discipline"].explode().unique()
    for disip in sorted(discipline_unique):
        data["discipline_" + str(disip)] = data["discipline"].apply(
            lambda x: disip in x
        )

    # clean the dates
    data[["multidays", "start_day", "end_day", "month", "year", "duration"]] = (
        data.apply(clean_dates, axis=1, result_type="expand")
    )

    # for each city find lat and long
    unique_cities = data["city"].unique()
    print(f"Found {len(unique_cities)} unique cities to process.")
    location_cache = {city: get_lat_long(city) for city in unique_cities}
    coordinates = data["city"].map(location_cache)
    data[["latitude", "longitude"]] = pd.DataFrame(coordinates.tolist(), index=data.index)

    # drop the columns
    data.drop(
        columns=["styles", "discipline", "date"], axis=1, inplace=True
    )

    return data

def get_race_details(html_content:str,name:str) -> list:
    """
    Parses the HTML content of a race detail page from finishers.com
    to find all distances and their corresponding elevation gains.

    Args:
        html_content: A string containing the full HTML of the page.

    Returns:
        A list of dictionaries, where each dictionary represents a single
        race distance and has 'distance' and 'elevation' keys.
        Returns an empty list if the HTML is malformed or no courses are found.
    """
    scraped_details = []
   
    # Create a BeautifulSoup object to parse the HTML
    soup = BeautifulSoup(html_content, 'html.parser')
    # Find all the <div> containers for each race distance
    top_row = soup.find_all("li",{"role":"tab"})
    panels = soup.find_all("div",{'role':"tabpanel"})
    if len(top_row) == len(panels):
        for i in range(0,len(panels)):
            try:
                # Extract the distance name from the <h3> title
                distance_name = top_row[i].select_one("h3",{'class':"mr-auto font-bold text-2xl text-gray-500"}).text.strip()
                elevation_gain = "N/A"
                

                info_block = panels[i].find('div', class_='style_Infos__BwuIj')
                
                if info_block:
                    elevation_li = info_block.find(lambda tag: tag.name == 'li' and 'Elevation gain' in tag.text)

                    if elevation_li:
                        # The value is in the last span inside this list item
                        elevation_span = elevation_li.find_all('span')[-1]
                        if elevation_span:
                            elevation_gain = elevation_span.text.strip()
                
                # Only add the data if both pieces were successfully found
                if distance_name and elevation_gain != "N/A":
                    distance_name = distance_name.replace('\u2009', ' ')
                    match = re.search(r'(\d+)mD\+', elevation_gain)
                    elevation_gain = match.group(1) if match else None
                    scraped_details.append({'name':name,'distance': distance_name, 'elevation': elevation_gain})

            except (AttributeError, TypeError):
                print('error')
                # If a specific card is missing a title or other key element, skip it
                continue
                
            except Exception:
                # If the entire page parsing fails, return an empty list
                return []
    return scraped_details


def transform_race_details(details:list|pd.DataFrame)->pd.DataFrame:
    data = pd.DataFrame(details)
    print(data)
    # remove  "by UTMB®" in name
    data.loc[:, "name"] = data["name"].str.replace("by UTMB®", "")
    data.loc[:, "name"] = data["name"].str.replace("by UTMB ®", "")
    data.loc[:, "name"] = data["name"].str.strip()

    # handle the distances: If km leave as is if MI then *1.6
    data['distance'] = data['distance'].str.replace(r'\s*km.*', '', case=False, regex=True).str.strip().astype(float)
    
    return data




def load_data_to_db(data: pd.DataFrame) -> None:
    """
    load the dataFrame to a duckdb instance
    """
    conn = duckdb.connect("data/utmb_db.duckdb")
    duck_tables = conn.sql("show all tables").df()
    if "UTMB" in duck_tables["name"].values:
        print("Table UTMB already exists in duckDB, it will be replaced")
        conn.sql("DROP TABLE UTMB")
    conn.sql("CREATE TABLE UTMB AS SELECT * FROM data;")
    return print("data successfully saved to duckDB")


if __name__ == "__main__":
    data_complete = []
    for p in range(1, 4):  # there are 3 pages with races
        url = f"https://www.finishers.com/en/courses?page={p}&series=utmbevent"
        page = utmb_extract_page(url, local=True)
        data_raw = utmb_extract_data(page)
        data_cleaned = utmb_extract_clean_data(data_raw)
        data_complete.extend(data_cleaned)
        print(len(data_complete))
    races_details =[]
    for race in data_complete:
        url = race.get("link")
        name = race.get("name")
        page = utmb_extract_page(url,local=True)
        details = get_race_details(page,name)
        races_details.extend(details) 
    print(f'extracted details for {len(races_details)}')
    ''' 
    
    url = "https://www.finishers.com/en/event/mallorca-by-utmb-r"
    name = "race.get"
    page = utmb_extract_page(url,local=True)
    details = get_race_details(page,name)
    races_details_clean = transform_race_details(details)
    print(races_details_clean)
    '''
    #save raw data 
    pd.DataFrame(races_details).to_csv('data/utmb_races_elevations_raw.csv',index=False)
    pd.DataFrame(data_complete).to_csv("data/utmb_data_raw.csv", index=False)

    # transform and clean raw data 
    races_details_clean = transform_race_details(races_details)
    data_cleaned = utmb_transform_data(data_complete)
    
    #save cleaned data 
    pd.DataFrame(races_details_clean).to_csv('data/utmb_races_elevations_clean.csv',index=False)
    data_cleaned.to_csv("data/utmb_data_clean.csv", index=False)
    
    # merge the 2 dfs
    print('merging the two datasets')
    data_final = pd.merge(data_cleaned,races_details_clean,on=['name','distance'])

    # save final data 
    data_final.to_csv('data/utmb_race_data_final.csv',index=False)
    #push to db 
    load_data_to_db(data_cleaned)
    #inspect db 
    conn = duckdb.connect("data/utmb_db.duckdb")
    data_cleaned = conn.sql("select * from UTMB")
    print(data_cleaned)
    tables = conn.sql("SHOW ALL TABLES")